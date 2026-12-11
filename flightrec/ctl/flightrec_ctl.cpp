// CLI control & live monitor utility for /dev/flightrec (native QNX devctl() on QNX 8.0).

#include <chrono>
#include <csignal>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

#include "flightrec/client.hpp"

namespace {

volatile sig_atomic_t g_stop = 0;
void on_sig(int) { g_stop = 1; }

void print_usage(const char* prog) {
  std::cout << "Usage: " << prog << " <command> [args] [--device <path>]\n"
            << "Commands:\n"
            << "  status                      Live /dev/flightrec counters (DCMD_FLIGHTREC_GET_STATS) and whether the recording is intact\n"
            << "  watch [interval_ms]         Live terminal monitor (default 250 ms refresh; Ctrl+C to exit)\n"
            << "  seal [reason]               Seal a crash-safe pre-fault .mcap snapshot via DCMD_FLIGHTREC_SEAL_SNAPSHOT\n"
            << "  fault <source> <reason>     Inject a structured fault marker & seal snapshot via DCMD_FLIGHTREC_INJECT_FAULT\n";
}

void print_stats(const flightrec_stats_t& s) {
  std::cout << std::fixed << std::setprecision(2)
            << "=== /dev/flightrec Status ===\n"
            << "Messages ingested : " << s.messages_ingested << "\n"
            << "Messages written  : " << s.messages_written << "\n"
            << "Bytes written     : " << s.bytes_written << "\n"
            << "Ring drops        : " << s.ring_drops << "\n"
            << "IPC latency (us)  : p50=" << (static_cast<double>(s.ipc_ingest_p50_ns) / 1000.0)
            << " | p99=" << (static_cast<double>(s.ipc_ingest_p99_ns) / 1000.0)
            << " | max=" << (static_cast<double>(s.ipc_ingest_max_ns) / 1000.0) << "\n"
            << "Active clients    : " << s.active_clients << "\n"
            << "Crashed clients   : " << s.crashed_clients << "\n"
            << "Fault events      : " << s.fault_events << "\n"
            << "Snapshots sealed  : " << s.snapshots_sealed << "\n"
            << "Clock cycles/sec  : " << s.qnx_cycles_per_sec << "\n"
            << "Active MCAP       : " << s.active_mcap_path << "\n"
            << "Last snapshot     : " << s.last_snapshot_path << "\n";
}

// Value of a string field in the daemon's flat status JSON; false if absent.
bool json_string_field(const std::string& json, const std::string& key, std::string& out) {
  const std::string marker = "\"" + key + "\":\"";
  size_t pos = json.find(marker);
  if (pos == std::string::npos) return false;
  out.clear();
  for (pos += marker.size(); pos < json.size() && json[pos] != '"'; ++pos) {
    if (json[pos] == '\\' && pos + 1 < json.size()) ++pos;
    out += json[pos];
  }
  return pos < json.size();
}

// Digits of a number field in the same JSON, or "" if absent.
std::string json_number_field(const std::string& json, const std::string& key) {
  const std::string marker = "\"" + key + "\":";
  size_t pos = json.find(marker);
  if (pos == std::string::npos) return "";
  std::string out;
  for (pos += marker.size(); pos < json.size() && json[pos] >= '0' && json[pos] <= '9'; ++pos) {
    out += json[pos];
  }
  return out;
}

// The stats struct is a fixed ABI with no room for these, so they come from the status JSON.
void print_recording_state(flightrec::Client& client) {
  std::string json;
  std::string error;
  if (!client.read_status_json(json) || !json_string_field(json, "recording_error", error)) return;
  const std::string throttled = json_number_field(json, "throttled_messages");
  const std::string deleted = json_number_field(json, "snapshots_deleted");
  if (!throttled.empty()) std::cout << "Throttled msgs    : " << throttled << " (--untrusted-rate-limit)\n";
  if (!deleted.empty()) std::cout << "Snapshots deleted : " << deleted << " (--max-snapshots / --max-snapshot-mb)\n";
  if (error.empty()) {
    std::cout << "Recording         : OK\n";
  } else {
    std::cout << "Recording         : FAILED (" << error
              << "); the live .mcap ends at the last good write\n";
  }
}

}  // namespace

int usage_error(const char* prog, const std::string& msg) {
  std::cerr << "[flightrec-ctl] " << msg << "\n";
  print_usage(prog);
  return 2;
}

int main(int argc, char** argv) {
  // --device may come anywhere: `status --device X` used to talk to the default
  // device and report its numbers as X's.
  std::string device_path;
  std::vector<std::string> args;
  for (int i = 1; i < argc; ++i) {
    const std::string a = argv[i];
    if (a == "-h" || a == "--help") {
      print_usage(argv[0]);
      return EXIT_SUCCESS;
    }
    if (a == "--device") {
      if (i + 1 >= argc) return usage_error(argv[0], "--device needs a path");
      device_path = argv[++i];
    } else if (a.size() > 1 && a[0] == '-') {
      return usage_error(argv[0], "Unknown option: " + a);
    } else {
      args.push_back(a);
    }
  }
  if (args.empty()) return usage_error(argv[0], "No command given");

  // Check the command line before connecting, so a typo is reported as a typo
  // rather than as "Failed to connect" when no daemon is running.
  const std::string cmd = args[0];
  const size_t extra = args.size() - 1;
  if (cmd != "status" && cmd != "watch" && cmd != "seal" && cmd != "fault") {
    return usage_error(argv[0], "Unknown command: " + cmd);
  }
  if (cmd == "fault" && extra != 2) return usage_error(argv[0], "fault needs <source> <reason>");
  if ((cmd == "status" && extra != 0) || ((cmd == "watch" || cmd == "seal") && extra > 1)) {
    return usage_error(argv[0], "Too many arguments for " + cmd);
  }
  int interval_ms = 250;
  if (cmd == "watch" && extra == 1) {
    const std::string& v = args[1];
    char* end = nullptr;
    const long ms = std::strtol(v.c_str(), &end, 10);
    if (v.empty() || v[0] < '0' || v[0] > '9' || *end != '\0' || ms < 50 || ms > 3600000) {
      return usage_error(argv[0], "watch interval must be 50-3600000 ms, not '" + v + "'");
    }
    interval_ms = static_cast<int>(ms);
  }

  flightrec::Client client;
  if (!client.connect(device_path)) {
    std::cerr << "[flightrec-ctl] Failed to connect to /dev/flightrec\n";
    return EXIT_FAILURE;
  }

  if (cmd == "status") {
    flightrec_stats_t s {};
    if (!client.get_stats(s)) {
      std::cerr << "[flightrec-ctl] DCMD_FLIGHTREC_GET_STATS failed\n";
      return EXIT_FAILURE;
    }
    print_stats(s);
    print_recording_state(client);
    return EXIT_SUCCESS;
  }

  if (cmd == "watch") {
    std::signal(SIGINT, on_sig);
    std::signal(SIGTERM, on_sig);

    flightrec_stats_t seed {};
    if (!client.get_stats(seed)) {
      std::cerr << "[flightrec-ctl] DCMD_FLIGHTREC_GET_STATS failed\n";
      return EXIT_FAILURE;
    }
    uint64_t prev_msgs = seed.messages_ingested;
    auto prev_t = std::chrono::steady_clock::now();

    while (!g_stop) {
      std::this_thread::sleep_for(std::chrono::milliseconds(interval_ms));
      if (g_stop) break;
      flightrec_stats_t s {};
      if (!client.get_stats(s)) {
        std::cerr << "[flightrec-ctl] Lost connection to /dev/flightrec\n";
        return EXIT_FAILURE;
      }
      auto now_t = std::chrono::steady_clock::now();
      double dt_s = std::chrono::duration<double>(now_t - prev_t).count();
      double rate = (dt_s > 0.0 && s.messages_ingested >= prev_msgs)
                        ? static_cast<double>(s.messages_ingested - prev_msgs) / dt_s
                        : 0.0;
      prev_msgs = s.messages_ingested;
      prev_t = now_t;
      std::cout << "\033[2J\033[H";
      print_stats(s);
      print_recording_state(client);
      std::cout << std::fixed << std::setprecision(1)
                << "Ingest rate       : " << rate << " msg/s\n";
      std::cout.flush();
    }
    return EXIT_SUCCESS;
  }

  if (cmd == "seal") {
    std::string reason = extra == 1 ? args[1] : "manual_cli";
    std::string snap;
    if (!client.seal_snapshot(reason, &snap)) {
      std::cerr << "[flightrec-ctl] DCMD_FLIGHTREC_SEAL_SNAPSHOT failed\n";
      return EXIT_FAILURE;
    }
    // The daemon replies with an empty path when it could not write the snapshot.
    if (snap.empty()) {
      std::cerr << "[flightrec-ctl] The daemon could not write the snapshot (see its log)\n";
      return EXIT_FAILURE;
    }
    std::cout << "Sealed crash-safe snapshot: " << snap << "\n";
    return EXIT_SUCCESS;
  }

  // cmd == "fault"
  const std::string& source = args[1];
  const std::string& reason = args[2];
  if (!client.inject_fault(FLIGHTREC_FAULT_MANUAL_TRIGGER, 3, source, reason, true)) {
    std::cerr << "[flightrec-ctl] DCMD_FLIGHTREC_INJECT_FAULT failed\n";
    return EXIT_FAILURE;
  }
  // The daemon seals on its writer thread, after --posttrigger-ms.
  std::cout << "Injected fault marker for source=" << source
            << "; the daemon will seal a snapshot (see `status` for its path)\n";
  return EXIT_SUCCESS;
}
