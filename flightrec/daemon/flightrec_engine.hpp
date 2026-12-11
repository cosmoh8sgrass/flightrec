#pragma once

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

#include "flightrec/protocol.h"
#include "mcap_sink.hpp"

namespace flightrec {

struct ClientRecord {
  uint32_t id = 0;
  std::string name;
  uint32_t criticality = FLIGHTREC_CRIT_SENSOR;
  int32_t pid = 0;
  uint32_t heartbeat_timeout_ms = 0;
  uint64_t last_seen_ms = 0;
  bool graceful_close = false;
  bool timeout_reported = false;
  // Token bucket for clients that registered as UNTRUSTED_AI or DIAGNOSTICS.
  double tokens = 0.0;
  uint64_t refill_ns = 0;
  // A separate small budget on /flightrec/logs, so a client throttled for flooding
  // can still send the ASan report it writes as it dies.
  double log_tokens = 0.0;
  uint64_t log_refill_ns = 0;
  uint64_t throttled = 0;
  uint64_t throttle_log_ms = 0;
};

// Transport-agnostic flight-recorder state machine shared by:
//  - resmgr_qnx.cpp (native QNX 8.0 /dev/flightrec Resource Manager)
//  - transport_posix.cpp (Linux host verification backend)
class FlightRecEngine {
 public:
  // untrusted_rate_limit: messages per second (1 s burst) a client registered as
  // UNTRUSTED_AI or DIAGNOSTICS may write; 0 = unlimited. The ring and the pre-trigger
  // history are shared, so without it a runaway planner pushes the controller's last
  // seconds out of the crash snapshot. Criticality is self-declared: this contains
  // bugs, not a hostile client.
  // A connection that never registered declared no criticality, so it gets the same
  // limit; all such connections share one budget, or opening more would multiply it.
  explicit FlightRecEngine(McapSink& sink, uint32_t untrusted_rate_limit = 0)
      : sink_(sink), rate_limit_(untrusted_rate_limit) {
    unregistered_.name = "unregistered";
    unregistered_.criticality = FLIGHTREC_CRIT_UNTRUSTED_AI;
  }

  static uint64_t mono_ms() {
    using namespace std::chrono;
    return static_cast<uint64_t>(
        duration_cast<milliseconds>(steady_clock::now().time_since_epoch())
            .count());
  }

  static uint64_t mono_ns() {
    using namespace std::chrono;
    return static_cast<uint64_t>(
        duration_cast<nanoseconds>(steady_clock::now().time_since_epoch()).count());
  }

  uint32_t register_client(const flightrec_reg_client_t& req, int32_t verified_pid) {
    std::lock_guard<std::mutex> lock(mu_);
    uint32_t id = next_client_id_++;
    ClientRecord rec;
    rec.id = id;
    rec.name = std::string(req.client_name,
                           strnlen(req.client_name, sizeof(req.client_name)));
    if (rec.name.empty()) {
      rec.name = "client_" + std::to_string(id);
    }
    rec.criticality = req.criticality;
    rec.pid = verified_pid > 0 ? verified_pid : req.client_pid;
    rec.heartbeat_timeout_ms = req.heartbeat_timeout_ms;
    rec.last_seen_ms = mono_ms();
    clients_[id] = rec;

    sink_.emit_log(2, rec.name,
                   "Registered with /dev/flightrec (pid=" +
                       std::to_string(rec.pid) + ", timeout_ms=" +
                       std::to_string(rec.heartbeat_timeout_ms) + ")");
    return id;
  }

  void mark_graceful_unregister(uint32_t client_id) {
    std::lock_guard<std::mutex> lock(mu_);
    auto it = clients_.find(client_id);
    if (it != clients_.end()) {
      it->second.graceful_close = true;
      sink_.emit_log(2, it->second.name,
                     "Graceful unregister received before close");
    }
  }

  void touch_heartbeat(uint32_t client_id) {
    std::lock_guard<std::mutex> lock(mu_);
    auto it = clients_.find(client_id);
    if (it != clients_.end()) {
      it->second.last_seen_ms = mono_ms();
      it->second.timeout_reported = false;
    }
  }

  // Invoked by QNX io_funcs.close_ocb (_PULSE_CODE_DISCONNECT) or POSIX EOF.
  // If client never called DCMD_FLIGHTREC_UNREGISTER_CLIENT, this is a
  // kernel-guaranteed process crash (kill -9 / SIGSEGV / OOM).
  void handle_client_disconnect(uint32_t client_id) {
    if (client_id == 0) return;
    ClientRecord rec {};
    bool found = false;
    {
      std::lock_guard<std::mutex> lock(mu_);
      auto it = clients_.find(client_id);
      if (it != clients_.end()) {
        rec = it->second;
        clients_.erase(it);
        found = true;
      }
    }
    if (!found) return;

    if (!rec.graceful_close) {
      crashed_clients_.fetch_add(1, std::memory_order_relaxed);
      const std::string reason =
          "Unexpected kernel disconnect from '" + rec.name + "' (pid=" +
          std::to_string(rec.pid) + ") without graceful unregister (crash/kill -9)";
      std::cerr << "[flightrec] CRASH DETECTED: " << reason << "\n";
      // Record fault into the rolling buffer and queue async snapshot seal on
      // the lower-priority MCAP writer thread (zero fsync blocking on RT IPC).
      sink_.emit_fault_event(FLIGHTREC_FAULT_KERNEL_DISCONNECT, 4, rec.name,
                             rec.pid, reason, "");
      sink_.request_async_snapshot("crash_" + rec.name);
    }
  }

  // The recorder itself is stopping with the client still connected: not a crash.
  void release_client_at_shutdown(uint32_t client_id) {
    std::string name;
    int32_t pid = 0;
    {
      std::lock_guard<std::mutex> lock(mu_);
      auto it = clients_.find(client_id);
      if (it == clients_.end()) return;
      name = it->second.name;
      pid = it->second.pid;
      clients_.erase(it);
    }
    sink_.emit_log(2, name,
                   "'" + name + "' (pid=" + std::to_string(pid) +
                       ") was still connected when the recorder stopped; not a crash");
  }

  // Invoked every 100 ms by QNX timer pulse (SIGEV_PULSE) or POSIX watchdog thread.
  void check_watchdogs() {
    std::vector<ClientRecord> expired;
    {
      std::lock_guard<std::mutex> lock(mu_);
      // Read under the lock: a heartbeat stored between an earlier read and here would
      // be newer than `now`, and the unsigned difference a false timeout.
      const uint64_t now = mono_ms();
      for (auto& kv : clients_) {
        auto& c = kv.second;
        // After a graceful unregister the client may take its time to close.
        if (c.heartbeat_timeout_ms > 0 && !c.timeout_reported && !c.graceful_close &&
            (now - c.last_seen_ms) > c.heartbeat_timeout_ms) {
          c.timeout_reported = true;
          expired.push_back(c);
        }
      }
    }
    for (const auto& c : expired) {
      const std::string reason =
          "Watchdog heartbeat timeout (>" +
          std::to_string(c.heartbeat_timeout_ms) + " ms) for '" + c.name +
          "' (pid=" + std::to_string(c.pid) + ")";
      std::cerr << "[flightrec] WATCHDOG TIMEOUT: " << reason << "\n";
      sink_.emit_fault_event(FLIGHTREC_FAULT_HEARTBEAT_TIMEOUT, 3, c.name,
                             c.pid, reason, "");
      sink_.request_async_snapshot("timeout_" + c.name);
    }
  }

  uint16_t register_schema(const flightrec_reg_schema_t& req) {
    std::string name(req.name, strnlen(req.name, sizeof(req.name)));
    std::string enc(req.encoding, strnlen(req.encoding, sizeof(req.encoding)));
    size_t dlen = std::min<size_t>(req.data_len, sizeof(req.data));
    std::string data(req.data, dlen);
    return sink_.register_schema(name, enc, data);
  }

  uint16_t register_channel(const flightrec_reg_channel_t& req) {
    std::string topic(req.topic, strnlen(req.topic, sizeof(req.topic)));
    std::string enc(req.encoding, strnlen(req.encoding, sizeof(req.encoding)));
    return sink_.register_channel(topic, enc, req.schema_id);
  }

  // 0, or the errno the writer gets back: EINVAL for a bad frame or a channel that
  // was never registered, EPROTO for another wire version, EAGAIN for a client over
  // its rate limit, EIO if the sink refused the record.
  int ingest_message(uint32_t client_id,
                     const flightrec_msg_hdr_t& hdr,
                     const void* payload,
                     uint64_t rx_time_ns) {
    if (hdr.magic != FLIGHTREC_MSG_MAGIC ||
        hdr.payload_len > FLIGHTREC_MAX_PAYLOAD_LEN) {
      return EINVAL;
    }
    // Another version may lay the header out differently; guessing would mis-record.
    if (hdr.version != FLIGHTREC_WIRE_VERSION) return EPROTO;
    // The MCAP writer would drop it, after it had been counted and mirrored live.
    if (!sink_.has_channel(hdr.channel_id)) return EINVAL;
    bool refuse = false;
    std::string name, warning;
    {
      std::lock_guard<std::mutex> lock(mu_);
      const uint64_t now_ms = mono_ms();
      ClientRecord* c = nullptr;
      if (client_id == 0) {
        c = &unregistered_;
      } else {
        auto it = clients_.find(client_id);
        if (it != clients_.end()) {
          c = &it->second;
          c->last_seen_ms = now_ms;  // a refused message still proves the client is alive
          c->timeout_reported = false;
        }
      }
      if (c != nullptr && is_rate_limited(*c) &&
          !take_token(c->tokens, c->refill_ns, static_cast<double>(rate_limit_),
                      static_cast<double>(rate_limit_)) &&
          !(hdr.channel_id == sink_.log_channel_id() &&
            take_token(c->log_tokens, c->log_refill_ns, kLogReserveBurst, kLogReservePerSec))) {
        refuse = true;
        ++c->throttled;
        throttled_total_.fetch_add(1, std::memory_order_relaxed);
        // Once per 5 s per client: the log record itself goes through the same ring.
        if (c->throttle_log_ms == 0 || now_ms - c->throttle_log_ms >= 5000) {
          c->throttle_log_ms = now_ms;
          name = c->name;
          warning = (client_id == 0
                         ? std::string("Refusing messages from connections that never registered")
                         : "Refusing messages from '" + c->name + "'") +
                    " over the limit of " + std::to_string(rate_limit_) +
                    " msg/s (--untrusted-rate-limit); " + std::to_string(c->throttled) +
                    " refused so far";
        }
      }
    }
    if (!warning.empty()) {
      std::cerr << "[flightrec] " << warning << "\n";
      sink_.emit_log(3, name, warning);
    }
    if (refuse) return EAGAIN;
    return sink_.enqueue_message(hdr.channel_id, hdr.sequence, rx_time_ns,
                                 hdr.publish_time_ns, payload, hdr.payload_len)
               ? 0
               : EIO;
  }

  void record_ipc_latency_ns(uint64_t duration_ns) {
    sink_.record_ipc_latency_ns(duration_ns);
  }

  void inject_fault(const flightrec_fault_req_t& req) {
    std::string src(req.source, strnlen(req.source, sizeof(req.source)));
    std::string reason(req.reason, strnlen(req.reason, sizeof(req.reason)));
    sink_.emit_fault_event(static_cast<flightrec_fault_kind_t>(req.fault_kind),
                           req.severity, src, req.offending_pid, reason, "");
    if (req.seal_snapshot) {
      sink_.request_async_snapshot("fault_" + src);
    }
  }

  std::string seal_snapshot(const std::string& reason) {
    return sink_.seal_snapshot(reason);
  }

  void fill_stats(flightrec_stats_t& out) {
    sink_.fill_stats(out);
    std::lock_guard<std::mutex> lock(mu_);
    out.active_clients = clients_.size();
    out.crashed_clients = crashed_clients_.load(std::memory_order_relaxed);
  }

  std::string status_json() {
    uint64_t active = 0;
    {
      std::lock_guard<std::mutex> lock(mu_);
      active = clients_.size();
    }
    return sink_.format_status_json(active,
                                    crashed_clients_.load(std::memory_order_relaxed),
                                    throttled_total_.load(std::memory_order_relaxed));
  }

 private:
  bool is_rate_limited(const ClientRecord& c) const {
    return rate_limit_ > 0 && (c.criticality == FLIGHTREC_CRIT_UNTRUSTED_AI ||
                               c.criticality == FLIGHTREC_CRIT_DIAGNOSTICS);
  }

  // Token bucket holding at most `cap` tokens, refilled at `per_sec`; starts full.
  static bool take_token(double& tokens, uint64_t& refill_ns, double cap, double per_sec) {
    const uint64_t now = mono_ns();
    tokens = refill_ns == 0
                 ? cap
                 : std::min(cap, tokens + static_cast<double>(now - refill_ns) * 1e-9 * per_sec);
    refill_ns = now;
    if (tokens < 1.0) return false;
    tokens -= 1.0;
    return true;
  }

  static constexpr double kLogReserveBurst = 8.0;
  static constexpr double kLogReservePerSec = 2.0;

  McapSink& sink_;
  const uint32_t rate_limit_;
  std::atomic<uint64_t> throttled_total_{0};
  std::mutex mu_;
  uint32_t next_client_id_ = 1;
  std::unordered_map<uint32_t, ClientRecord> clients_;
  ClientRecord unregistered_;
  std::atomic<uint64_t> crashed_clients_{0};
};

// Platform transport entry point (implemented by resmgr_qnx.cpp on QNX 8.0
// or transport_posix.cpp on Linux host builds).
int run_flightrec_server(FlightRecEngine& engine,
                         const std::string& device_path,
                         int ipc_rt_priority,
                         std::atomic<bool>& stop_flag);

#if !defined(__QNX__) && !defined(__QNXNTO__)
// False, with the reason on stderr, if the socket path is too long or another daemon
// serves it. Asked before the recording is created, so a daemon that cannot start
// leaves no empty flightrec_live_*.mcap behind.
bool device_usable(const std::string& device_path);
#endif

}  // namespace flightrec
