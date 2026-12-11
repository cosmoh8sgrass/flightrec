#include <atomic>
#include <cerrno>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <string>

#include "flightrec_engine.hpp"
#include "mcap_sink.hpp"
#include "flightrec/cli.hpp"

namespace {

std::atomic<bool> g_stop{false};

void handle_signal(int) {
  g_stop.store(true, std::memory_order_release);
}

void print_usage(const char* prog) {
  std::cout << "Usage: " << prog << " [options]\n"
            << "  --out-dir <dir>         Output directory for .mcap recordings (default: /tmp/flightrec_recordings)\n"
            << "  --device <path>         Device/socket path (default: /dev/flightrec on QNX, /tmp/flightrec.sock on Linux)\n"
            << "  --compression <mode>    none | lz4 | zstd (default: none)\n"
            << "  --live-port <port>      TCP port for Foxglove live mirror, 0 to disable (default: 9876)\n"
            << "  --pretrigger <slots>    Pre-fault rolling history slots (default: 1200)\n"
            << "  --posttrigger-ms <ms>   Post-fault capture delay before sealing incident .mcap (default: 0)\n"
            << "  --ipc-prio <prio>       QNX SCHED_FIFO priority of the IPC receive thread before its first\n"
            << "                          message; it then runs at each sender's priority (default: 20)\n"
            << "  --writer-prio <prio>    QNX SCHED_FIFO priority for MCAP writer (default: 10)\n"
            << "  --max-snapshots <n>     Keep at most n incident_*.mcap files, deleting the oldest;\n"
            << "                          the newest crash snapshot is always kept (default: 0 = no limit)\n"
            << "  --max-snapshot-mb <mb>  Same, by total size of incident_*.mcap files (default: 0 = no limit)\n"
            << "  --flush-ms <ms>         Write and fsync the live recording at least this often, which bounds\n"
            << "                          what a power cut or a killed recorder loses (default: 500, 0 = only\n"
            << "                          when a 64 KiB chunk fills)\n"
            << "  --untrusted-rate-limit <n>  Messages per second a client registered as UNTRUSTED_AI or\n"
            << "                          DIAGNOSTICS may write; more get EAGAIN. Connections that never\n"
            << "                          registered share one such budget (default: 200, 0 = no limit)\n";
}

// Whole non-negative decimal number, or false.
bool parse_count(const char* s, unsigned long long& out) {
  if (s == nullptr || *s < '0' || *s > '9') return false;
  char* end = nullptr;
  errno = 0;
  out = std::strtoull(s, &end, 10);
  return errno == 0 && *end == '\0';
}

}  // namespace

int main(int argc, char** argv) {
  flightrec::SinkConfig cfg;
  std::string device_path;
  int ipc_rt_priority = 20;
  // Ten times what the demo planner writes (20 Hz) leaves room for bursts of its own
  // logs, while a runaway one still cannot crowd the controller out of the history.
  uint32_t untrusted_rate_limit = 200;

  for (int i = 1; i < argc; ++i) {
    std::string arg = argv[i];
    if (arg == "--out-dir" && i + 1 < argc) {
      cfg.output_dir = argv[++i];
    } else if (arg == "--device" && i + 1 < argc) {
      device_path = argv[++i];
    } else if (arg == "--compression" && i + 1 < argc) {
      cfg.compression = argv[++i];
    } else if (arg == "--live-port" && i + 1 < argc) {
      int port = 0;
      if (!flightrec::parse_option("flightrec", arg, argv[++i], 0, 65535, port)) return 2;
      cfg.live_tcp_port = static_cast<uint16_t>(port);
    } else if (arg == "--pretrigger" && i + 1 < argc) {
      // Each slot preallocates a full 16 KiB payload, and 0 slots would divide by zero.
      int slots = 0;
      if (!flightrec::parse_option("flightrec", arg, argv[++i], 1, 20000, slots)) return 2;
      cfg.pretrigger_slots = static_cast<size_t>(slots);
    } else if (arg == "--posttrigger-ms" && i + 1 < argc) {
      int v = 0;
      if (!flightrec::parse_option("flightrec", arg, argv[++i], 0, 60000, v)) return 2;
      cfg.posttrigger_ms = static_cast<uint32_t>(v);
    } else if (arg == "--ipc-prio" && i + 1 < argc) {
      if (!flightrec::parse_option("flightrec", arg, argv[++i], 1, 255, ipc_rt_priority)) return 2;
    } else if (arg == "--writer-prio" && i + 1 < argc) {
      if (!flightrec::parse_option("flightrec", arg, argv[++i], 1, 255, cfg.writer_rt_priority)) {
        return 2;
      }
    } else if ((arg == "--max-snapshots" || arg == "--max-snapshot-mb") && i + 1 < argc) {
      unsigned long long v = 0;
      if (!parse_count(argv[++i], v) || v > (1ULL << 40)) {
        std::cerr << "[flightrec] " << arg << " must be a whole number (0 = no limit)\n";
        return 2;
      }
      if (arg == "--max-snapshots") {
        cfg.max_snapshots = static_cast<size_t>(v);
      } else {
        cfg.max_snapshot_bytes = static_cast<uint64_t>(v) * 1024 * 1024;
      }
    } else if (arg == "--flush-ms" && i + 1 < argc) {
      unsigned long long v = 0;
      if (!parse_count(argv[++i], v) || v > 3600000) {
        std::cerr << "[flightrec] --flush-ms must be 0-3600000 milliseconds\n";
        return 2;
      }
      cfg.flush_ms = static_cast<uint32_t>(v);
    } else if (arg == "--untrusted-rate-limit" && i + 1 < argc) {
      unsigned long long v = 0;
      if (!parse_count(argv[++i], v) || v > 1000000) {
        std::cerr << "[flightrec] --untrusted-rate-limit must be 0-1000000 messages per second\n";
        return 2;
      }
      untrusted_rate_limit = static_cast<uint32_t>(v);
    } else if (arg == "-h" || arg == "--help") {
      print_usage(argv[0]);
      return EXIT_SUCCESS;
    } else {
      // A typo used to be ignored, so the daemon ran with defaults nobody asked for.
      std::cerr << "[flightrec] Unknown option or missing value: " << arg << "\n";
      print_usage(argv[0]);
      return 2;
    }
  }

  const std::string codec_problem = flightrec::McapSink::compression_problem(cfg.compression);
  if (!codec_problem.empty()) {
    std::cerr << "[flightrec] --compression " << cfg.compression << ": " << codec_problem << "\n";
    return EXIT_FAILURE;
  }

  std::signal(SIGINT, handle_signal);
  std::signal(SIGTERM, handle_signal);
  std::signal(SIGPIPE, SIG_IGN);
  // Hitting a file size limit must surface as a write error the sink reports,
  // not kill the recorder (and the black box with it).
  std::signal(SIGXFSZ, SIG_IGN);

#if !defined(__QNX__) && !defined(__QNXNTO__)
  if (!flightrec::device_usable(device_path)) return EXIT_FAILURE;
#endif
  flightrec::McapSink sink(cfg);
  if (!sink.start()) {
    std::cerr << "[flightrec] Failed to initialize MCAP sink\n";
    return EXIT_FAILURE;
  }

  flightrec::FlightRecEngine engine(sink, untrusted_rate_limit);
  int rc = flightrec::run_flightrec_server(engine, device_path, ipc_rt_priority,
                                           g_stop);
  sink.stop();
  if (rc == EXIT_SUCCESS) {
    std::cout << "[flightrec] Clean shutdown complete; live MCAP sealed.\n";
  } else {
    std::cerr << "[flightrec] Stopped after the error above; live MCAP sealed.\n";
  }
  return rc;
}
