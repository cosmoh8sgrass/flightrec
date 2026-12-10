#include <atomic>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <string>

#include "flightrec_engine.hpp"
#include "mcap_sink.hpp"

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
            << "  --ipc-prio <prio>       QNX SCHED_FIFO priority for IPC receiver (default: 20)\n"
            << "  --writer-prio <prio>    QNX SCHED_FIFO priority for MCAP writer (default: 10)\n";
}

}  // namespace

int main(int argc, char** argv) {
  flightrec::SinkConfig cfg;
  std::string device_path;
  int ipc_rt_priority = 20;

  for (int i = 1; i < argc; ++i) {
    std::string arg = argv[i];
    if (arg == "--out-dir" && i + 1 < argc) {
      cfg.output_dir = argv[++i];
    } else if (arg == "--device" && i + 1 < argc) {
      device_path = argv[++i];
    } else if (arg == "--compression" && i + 1 < argc) {
      cfg.compression = argv[++i];
    } else if (arg == "--live-port" && i + 1 < argc) {
      cfg.live_tcp_port = static_cast<uint16_t>(std::atoi(argv[++i]));
    } else if (arg == "--pretrigger" && i + 1 < argc) {
      cfg.pretrigger_slots = static_cast<size_t>(std::atoi(argv[++i]));
    } else if (arg == "--posttrigger-ms" && i + 1 < argc) {
      int v = std::atoi(argv[++i]);
      if (v < 0) v = 0;
      if (v > 60000) v = 60000;
      cfg.posttrigger_ms = static_cast<uint32_t>(v);
    } else if (arg == "--ipc-prio" && i + 1 < argc) {
      ipc_rt_priority = std::atoi(argv[++i]);
    } else if (arg == "--writer-prio" && i + 1 < argc) {
      cfg.writer_rt_priority = std::atoi(argv[++i]);
    } else if (arg == "-h" || arg == "--help") {
      print_usage(argv[0]);
      return EXIT_SUCCESS;
    }
  }

  std::signal(SIGINT, handle_signal);
  std::signal(SIGTERM, handle_signal);
  std::signal(SIGPIPE, SIG_IGN);

  flightrec::McapSink sink(cfg);
  if (!sink.start()) {
    std::cerr << "[flightrec] Failed to initialize MCAP sink\n";
    return EXIT_FAILURE;
  }

  flightrec::FlightRecEngine engine(sink);
  int rc = flightrec::run_flightrec_server(engine, device_path, ipc_rt_priority,
                                           g_stop);
  sink.stop();
  std::cout << "[flightrec] Clean shutdown complete; live MCAP sealed.\n";
  return rc;
}
