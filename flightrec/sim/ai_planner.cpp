// Untrusted AI Trajectory Planner with deterministic fault-injection modes.
// Sends control commands via UDP to veh_ctrl AND logs every decision to
// /dev/flightrec. Supports runaway, stall, real SIGSEGV crash, real ASan
// heap-buffer-overflow (`asan` / `sequence-asan`), and full sequence modes.

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include "flightrec/client.hpp"
#include "flightrec/cli.hpp"
#include "flightrec/foxglove_schemas.hpp"
#include "flightrec/sanitizer_report.hpp"

namespace {

std::atomic<bool> g_stop{false};
void on_sig(int) { g_stop.store(true); }

struct AiUdpCmd {
  uint32_t magic;
  uint32_t seq;
  uint64_t sent_time_ns;
  double   target_speed_mps;
  double   target_steering_rad;
  double   confidence;
};

constexpr uint32_t kAiCmdMagic = 0x4149434Du;

void print_usage(const char* prog) {
  std::cerr << "Usage: " << prog << " [--device <path>] [--udp-port <port>]\n"
            << "         [--fault-mode none|runaway|stall|crash|asan|sequence|sequence-asan|flood]\n"
            << "         [--fault-after-ms <ms>] [--duration-ms <ms>]\n";
}

struct PlannerTelemetryBuf {
  uint32_t channel;
  char     label[16];
};

__attribute__((noinline)) void trigger_heap_overflow(const char* payload) {
  auto* volatile pkt = new PlannerTelemetryBuf();
  pkt->channel = 1;
  const char* volatile src = payload;
  const size_t len = std::strlen(const_cast<const char*>(src));
  // Intentional 5-byte heap-buffer-overflow (21 bytes into 16-byte label field,
  // overflowing past the 20-byte allocation). Under AddressSanitizer or QNX
  // librcheck, this aborts the process immediately and triggers a genuine
  // microkernel _PULSE_CODE_DISCONNECT in /dev/flightrec.
  std::memcpy(const_cast<char*>(pkt->label), const_cast<const char*>(src), len);
  std::fprintf(stderr,
               "[ai_planner] Overflow wrote channel=%u label=%.16s "
               "(no sanitizer active; raising SIGSEGV)\n",
               pkt->channel, const_cast<const char*>(pkt->label));
  delete pkt;
  std::fflush(stdout);
  std::fflush(stderr);
  std::signal(SIGSEGV, SIG_DFL);
  std::raise(SIGSEGV);
}

[[noreturn]] void trigger_real_sigsegv() {
  std::fflush(stdout);
  std::fflush(stderr);
  std::signal(SIGSEGV, SIG_DFL);
  std::raise(SIGSEGV);
  _exit(139);
}

}  // namespace

int main(int argc, char** argv) {
  std::string device_path;
  // Modes: none | runaway | stall | crash | asan | sequence | sequence-asan
  std::string fault_mode = "sequence";
  int fault_after_ms = 2000;
  int duration_ms = 6000;
  int udp_port = 15555;

  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--device" && i + 1 < argc) device_path = argv[++i];
    else if (a == "--fault-mode" && i + 1 < argc) fault_mode = argv[++i];
    else if (a == "--fault-after-ms" && i + 1 < argc) {
      if (!flightrec::parse_option("ai_planner", a, argv[++i], 0, 86400000, fault_after_ms)) return 2;
    } else if (a == "--duration-ms" && i + 1 < argc) {
      if (!flightrec::parse_option("ai_planner", a, argv[++i], 0, 86400000, duration_ms)) return 2;
    } else if (a == "--udp-port" && i + 1 < argc) {
      if (!flightrec::parse_option("ai_planner", a, argv[++i], 1, 65535, udp_port)) return 2;
    }
    else if (a == "-h" || a == "--help") { print_usage(argv[0]); return EXIT_SUCCESS; }
    else {
      std::cerr << "[ai_planner] Unknown option or missing value: " << a << "\n";
      print_usage(argv[0]);
      return 2;
    }
  }
  // An unknown mode used to run as "none", so a typo silently produced no fault.
  static const char* const kModes[] = {"none", "runaway", "stall", "crash",
                                       "asan", "sequence", "sequence-asan", "flood"};
  bool mode_ok = false;
  for (const char* m : kModes) mode_ok = mode_ok || fault_mode == m;
  if (!mode_ok) {
    std::cerr << "[ai_planner] Unknown --fault-mode '" << fault_mode << "'\n";
    print_usage(argv[0]);
    return 2;
  }

  std::signal(SIGINT, on_sig);
  std::signal(SIGTERM, on_sig);

  flightrec::Client client;
  for (int attempt = 0; attempt < 30 && !g_stop.load(); ++attempt) {
    if (client.connect(device_path)) break;
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
  }
  if (!client.is_connected()) {
    std::cerr << "[ai_planner] Could not connect to /dev/flightrec\n";
    return EXIT_FAILURE;
  }

  // Register with tight 600 ms heartbeat deadline so /dev/flightrec watchdog catches freezes
  if (!client.register_client("ai_planner", FLIGHTREC_CRIT_UNTRUSTED_AI, 600)) {
    std::cerr << "[ai_planner] /dev/flightrec rejected the client registration\n";
    return EXIT_FAILURE;
  }
  uint16_t cmd_schema = client.register_schema(
      flightrec::schemas::kPlannerCommandName, "jsonschema",
      flightrec::schemas::kPlannerCommandJson);
  uint16_t ch_cmd = client.register_channel("/planner/command", "json", cmd_schema);
  if (ch_cmd == 0) {
    std::cerr << "[ai_planner] Could not register /planner/command with /dev/flightrec\n";
    return EXIT_FAILURE;
  }
  // flood: a debug-trace bug that logs in a tight loop, while the planner still sends
  // its 20 Hz commands. It is how an untrusted client loads the shared recorder.
  uint16_t ch_trace = 0;
  if (fault_mode == "flood") {
    ch_trace = client.register_channel(
        "/planner/trace", "json",
        client.register_schema(flightrec::schemas::kFoxgloveLogName, "jsonschema",
                               flightrec::schemas::kFoxgloveLogJson));
    if (ch_trace == 0) {
      std::cerr << "[ai_planner] Could not register /planner/trace with /dev/flightrec\n";
      return EXIT_FAILURE;
    }
  }
  uint64_t flood_tried = 0, flood_refused = 0;
  std::chrono::steady_clock::time_point flood_start {};

  if (flightrec::sanitizer_report::install_asan_forwarder(client, "ai_planner")) {
    std::cout << "[ai_planner] AddressSanitizer active: its report will be recorded in /dev/flightrec\n";
  }

  int ufd = ::socket(AF_INET, SOCK_DGRAM, 0);
  struct sockaddr_in dst {};
  dst.sin_family = AF_INET;
  dst.sin_port = htons(static_cast<uint16_t>(udp_port));
  ::inet_pton(AF_INET, "127.0.0.1", &dst.sin_addr);

  const auto start = std::chrono::steady_clock::now();
  uint32_t seq = 0;

  std::cout << "[ai_planner] Started (fault_mode=" << fault_mode
            << ", fault_after_ms=" << fault_after_ms << ")\n";

  while (!g_stop.load()) {
    auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
                       std::chrono::steady_clock::now() - start)
                       .count();
    if (duration_ms > 0 && elapsed >= duration_ms) break;

    double target_speed = 9.5 + 1.2 * std::sin(static_cast<double>(seq) * 0.08);
    double target_steer = 0.06 * std::sin(static_cast<double>(seq) * 0.12);
    double confidence = 0.96;
    std::string mode = "NOMINAL";

    if (fault_mode == "runaway" && elapsed >= fault_after_ms) {
      target_speed = 42.5;  // Unsafe hallucinated velocity (> 14 m/s envelope!)
      target_steer = 0.85;
      confidence = 0.31;
      mode = "HALLUCINATED_RUNAWAY";
    } else if (fault_mode == "stall" && elapsed >= fault_after_ms) {
      std::cerr << "[ai_planner] Injecting 1200ms inference stall...\n";
      std::this_thread::sleep_for(std::chrono::milliseconds(1200));
      fault_mode = "none";
      continue;
    } else if (fault_mode == "crash" && elapsed >= fault_after_ms) {
      std::cerr << "[ai_planner] Raising real SIGSEGV (no graceful unregister)!\n";
      // Abrupt signal crash without calling client.disconnect(true):
      // QNX kernel immediately delivers _PULSE_CODE_DISCONNECT to /dev/flightrec!
      trigger_real_sigsegv();
    } else if (fault_mode == "asan" && elapsed >= fault_after_ms) {
      std::cerr << "[ai_planner] Triggering intentional heap-buffer-overflow for AddressSanitizer!\n";
      std::fflush(stdout);
      std::fflush(stderr);
      trigger_heap_overflow("QNX8_AI_OVERFLOW_DATA");
    } else if (fault_mode == "sequence" || fault_mode == "sequence-asan") {
      if (elapsed >= fault_after_ms + 1500) {
        if (fault_mode == "sequence-asan") {
          std::cerr << "[ai_planner] Sequence phase 3: triggering intentional heap-buffer-overflow (ASan)!\n";
          std::fflush(stdout);
          std::fflush(stderr);
          trigger_heap_overflow("QNX8_AI_OVERFLOW_DATA");
        } else {
          std::cerr << "[ai_planner] Sequence phase 3: raising real SIGSEGV!\n";
          trigger_real_sigsegv();
        }
      } else if (elapsed >= fault_after_ms) {
        target_speed = 42.5;
        target_steer = 0.72;
        confidence = 0.28;
        mode = "HALLUCINATED_RUNAWAY";
      }
    }

    const uint64_t ts_ns = flightrec::realtime_now_ns();
    AiUdpCmd udp_cmd{kAiCmdMagic, seq, ts_ns, target_speed, target_steer, confidence};
    (void)::sendto(ufd, &udp_cmd, sizeof(udp_cmd), 0,
                   reinterpret_cast<struct sockaddr*>(&dst), sizeof(dst));

    std::ostringstream oss;
    oss << std::fixed << std::setprecision(4)
        << "{"
        << "\"timestamp_ns\":" << ts_ns << ","
        << "\"seq\":" << seq << ","
        << "\"target_speed_mps\":" << target_speed << ","
        << "\"target_steering_rad\":" << target_steer << ","
        << "\"confidence\":" << confidence << ","
        << "\"mode\":\"" << mode << "\""
        << "}";
    client.publish_json(ch_cmd, seq++, oss.str(), ts_ns);

    const auto next_tick = std::chrono::steady_clock::now() + std::chrono::milliseconds(50);
    if (ch_trace != 0 && elapsed >= fault_after_ms) {
      if (flood_tried == 0) flood_start = std::chrono::steady_clock::now();
      std::string trace;
      while (!g_stop.load() && std::chrono::steady_clock::now() < next_tick) {
        const uint64_t t = flightrec::realtime_now_ns();
        trace = "{\"timestamp\":{\"sec\":" + std::to_string(t / 1000000000ULL) +
                ",\"nsec\":" + std::to_string(t % 1000000000ULL) +
                "},\"level\":1,\"message\":\"trace " + std::to_string(flood_tried) +
                ": re-scoring candidate trajectories " + std::string(400, '.') +
                "\",\"name\":\"ai_planner\",\"file\":\"ai_planner.cpp\",\"line\":0}";
        if (!client.publish_json(ch_trace, static_cast<uint32_t>(flood_tried), trace, t)) {
          ++flood_refused;
        }
        ++flood_tried;
      }
    } else {
      std::this_thread::sleep_until(next_tick);
    }
  }

  ::close(ufd);
  client.disconnect(true);
  if (flood_tried > 0) {
    const double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - flood_start).count();
    std::cout << "[ai_planner] Flood: tried " << flood_tried << " trace messages in " << std::fixed
              << std::setprecision(1) << secs << " s (" << static_cast<uint64_t>(flood_tried / std::max(secs, 0.001))
              << "/s); /dev/flightrec refused " << flood_refused << "\n";
  }
  std::cout << "[ai_planner] Graceful exit.\n";
  return EXIT_SUCCESS;
}
