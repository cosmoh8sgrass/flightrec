#pragma once

// Puts a sanitizer's own error report into the black box. When AddressSanitizer
// finds a memory error it prints the report to stderr and aborts; stderr is lost
// with the process, so the sealed incident .mcap would only show *that* the
// client died (kernel disconnect), not *why*. ASan calls this callback with the
// full report text before it aborts, while the /dev/flightrec connection is still
// open, so the report lands in the ring ahead of the disconnect pulse.
//
// Everything reachable from the callback avoids the heap: the process is in the
// middle of an ASan error report and the allocator must not be re-entered.

#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>

#include <unistd.h>

#include "flightrec/client.hpp"
#include "flightrec/foxglove_schemas.hpp"

#if defined(__SANITIZE_ADDRESS__)
#define FLIGHTREC_HAS_ASAN 1
#elif defined(__has_feature)
#if __has_feature(address_sanitizer)
#define FLIGHTREC_HAS_ASAN 1
#endif
#endif

#if defined(FLIGHTREC_HAS_ASAN)
// Weak so a sanitizer runtime that lacks the hook still links; the forwarder
// then reports itself as unavailable instead of failing the build.
extern "C" void __asan_set_error_report_callback(void (*callback)(const char*))
    __attribute__((weak));
#endif

namespace flightrec {
namespace sanitizer_report {

// foxglove.Log levels: 1 DEBUG, 2 INFO, 3 WARNING, 4 ERROR, 5 FATAL.
constexpr uint32_t kLogLevelFatal = 5;
constexpr const char* kLogTopic = "/flightrec/logs";

struct State {
  Client* client = nullptr;
  uint16_t log_channel = 0;
  uint32_t seq = 0;
  char name[FLIGHTREC_MAX_NAME_LEN] = {};
};

inline State& state() {
  static State s;
  return s;
}

inline char g_payload[FLIGHTREC_MAX_PAYLOAD_LEN];

// Appends `src` to dst[pos..cap) as JSON string content, dropping ANSI colour
// sequences (ASan colours its report when stderr is a terminal). Returns the new
// length; sets *truncated when `src` did not fit.
inline size_t append_json_escaped(char* dst, size_t pos, size_t cap,
                                  const char* src, bool* truncated) {
  static const char kHex[] = "0123456789abcdef";
  for (const char* p = src; *p != '\0'; ++p) {
    const unsigned char c = static_cast<unsigned char>(*p);
    if (c == 0x1b && p[1] == '[') {
      p += 2;
      while (*p != '\0' && !(*p >= 0x40 && *p <= 0x7e)) ++p;
      if (*p == '\0') break;
      continue;
    }
    char esc[6];
    size_t n = 0;
    switch (c) {
      case '"':  esc[0] = '\\'; esc[1] = '"';  n = 2; break;
      case '\\': esc[0] = '\\'; esc[1] = '\\'; n = 2; break;
      case '\n': esc[0] = '\\'; esc[1] = 'n';  n = 2; break;
      case '\r': esc[0] = '\\'; esc[1] = 'r';  n = 2; break;
      case '\t': esc[0] = '\\'; esc[1] = 't';  n = 2; break;
      default:
        if (c < 0x20) {
          esc[0] = '\\'; esc[1] = 'u'; esc[2] = '0'; esc[3] = '0';
          esc[4] = kHex[c >> 4]; esc[5] = kHex[c & 0xf];
          n = 6;
        } else {
          esc[0] = static_cast<char>(c);
          n = 1;
        }
    }
    if (pos + n > cap) {
      *truncated = true;
      return pos;
    }
    std::memcpy(dst + pos, esc, n);
    pos += n;
  }
  return pos;
}

// One-line summary for the fault marker, e.g.
// "AddressSanitizer: heap-buffer-overflow (WRITE of size 21)".
inline void summarize(const char* report, char* out, size_t cap) {
  out[0] = '\0';
  const char* err = std::strstr(report, "AddressSanitizer: ");
  if (err == nullptr) {
    std::snprintf(out, cap, "AddressSanitizer error (no summary line)");
    return;
  }
  const char* kind = err + std::strlen("AddressSanitizer: ");
  const size_t kind_len = std::strcspn(kind, " \n");
  const char* access = std::strstr(report, "WRITE of size ");
  if (access == nullptr) access = std::strstr(report, "READ of size ");
  if (access != nullptr) {
    size_t keep = static_cast<size_t>(std::strstr(access, "size ") - access) + 5;
    while (access[keep] >= '0' && access[keep] <= '9') ++keep;
    std::snprintf(out, cap, "AddressSanitizer: %.*s (%.*s)",
                  static_cast<int>(kind_len), kind, static_cast<int>(keep), access);
  } else {
    std::snprintf(out, cap, "AddressSanitizer: %.*s", static_cast<int>(kind_len), kind);
  }
}

inline void on_asan_report(const char* report) {
  State& s = state();
  if (s.client == nullptr || !s.client->is_connected() || report == nullptr) {
    return;
  }
  const uint64_t ts = realtime_now_ns();
  constexpr const char kSuffix[] = "\"}";
  constexpr const char kTruncMark[] = "\\n[report truncated to fit one /dev/flightrec message]";
  const size_t cap = sizeof(g_payload) - sizeof(kSuffix) - sizeof(kTruncMark);

  int head = std::snprintf(
      g_payload, cap,
      "{\"timestamp\":{\"sec\":%llu,\"nsec\":%llu},\"level\":%u,\"name\":\"%s\","
      "\"file\":\"AddressSanitizer\",\"line\":0,\"message\":\"",
      static_cast<unsigned long long>(ts / 1000000000ULL),
      static_cast<unsigned long long>(ts % 1000000000ULL), kLogLevelFatal, s.name);
  if (head <= 0 || static_cast<size_t>(head) >= cap) {
    return;
  }
  bool truncated = false;
  size_t pos = append_json_escaped(g_payload, static_cast<size_t>(head), cap, report, &truncated);
  if (truncated) {
    std::memcpy(g_payload + pos, kTruncMark, sizeof(kTruncMark) - 1);
    pos += sizeof(kTruncMark) - 1;
  }
  std::memcpy(g_payload + pos, kSuffix, sizeof(kSuffix) - 1);
  pos += sizeof(kSuffix) - 1;

  const bool logged = s.client->publish(s.log_channel, s.seq++, g_payload, pos, ts);

  char summary[FLIGHTREC_MAX_REASON_LEN];
  summarize(report, summary, sizeof(summary));
  const bool marked = s.client->inject_fault(FLIGHTREC_FAULT_SANITIZER, 4, s.name, summary,
                                             /*seal_snapshot=*/false);

  char line[256];
  int n = std::snprintf(line, sizeof(line),
                        "[flightrec] ASan report forwarded to /dev/flightrec: log=%s (%zu bytes%s), "
                        "fault marker=%s\n",
                        logged ? "ok" : "FAILED", pos, truncated ? ", truncated" : "",
                        marked ? "ok" : "FAILED");
  if (n > 0) {
    const size_t len = static_cast<size_t>(n) < sizeof(line) ? static_cast<size_t>(n) : sizeof(line) - 1;
    const ssize_t ignored = ::write(STDERR_FILENO, line, len);
    (void)ignored;
  }
}

// Returns true when the process is built with ASan and the runtime accepted the
// callback. `client` must stay connected for the life of the process.
inline bool install_asan_forwarder(Client& client, const char* name) {
#if defined(FLIGHTREC_HAS_ASAN)
  if (__asan_set_error_report_callback == nullptr) {
    return false;
  }
  const uint16_t schema = client.register_schema(schemas::kFoxgloveLogName, "jsonschema",
                                                 schemas::kFoxgloveLogJson);
  const uint16_t channel = client.register_channel(kLogTopic, "json", schema);
  if (schema == 0 || channel == 0) {
    return false;
  }
  State& s = state();
  s.client = &client;
  s.log_channel = channel;
  std::strncpy(s.name, name, sizeof(s.name) - 1);
  __asan_set_error_report_callback(&on_asan_report);
  return true;
#else
  (void)client;
  (void)name;
  return false;
#endif
}

}  // namespace sanitizer_report
}  // namespace flightrec
