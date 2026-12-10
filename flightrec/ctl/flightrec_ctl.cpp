// CLI control utility for /dev/flightrec (uses native QNX devctl() on QNX 8.0).

#include <cstdlib>
#include <iostream>
#include <string>

#include "flightrec/client.hpp"

namespace {

void print_usage(const char* prog) {
  std::cout << "Usage: " << prog << " [--device <path>] <command> [args]\n"
            << "Commands:\n"
            << "  status                      Query live /dev/flightrec counters via DCMD_FLIGHTREC_GET_STATS\n"
            << "  seal [reason]               Seal a crash-safe pre-fault .mcap snapshot via DCMD_FLIGHTREC_SEAL_SNAPSHOT\n"
            << "  fault <source> <reason>     Inject a structured fault marker & seal snapshot via DCMD_FLIGHTREC_INJECT_FAULT\n";
}

}  // namespace

int main(int argc, char** argv) {
  std::string device_path;
  int idx = 1;
  if (idx + 1 < argc && std::string(argv[idx]) == "--device") {
    device_path = argv[idx + 1];
    idx += 2;
  }
  if (idx >= argc) {
    print_usage(argv[0]);
    return EXIT_FAILURE;
  }

  const std::string cmd = argv[idx++];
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
    std::cout << "=== /dev/flightrec Status ===\n"
              << "Messages ingested : " << s.messages_ingested << "\n"
              << "Messages written  : " << s.messages_written << "\n"
              << "Bytes written     : " << s.bytes_written << "\n"
              << "Ring drops        : " << s.ring_drops << "\n"
              << "Active clients    : " << s.active_clients << "\n"
              << "Crashed clients   : " << s.crashed_clients << "\n"
              << "Fault events      : " << s.fault_events << "\n"
              << "Snapshots sealed  : " << s.snapshots_sealed << "\n"
              << "Clock cycles/sec  : " << s.qnx_cycles_per_sec << "\n"
              << "Active MCAP       : " << s.active_mcap_path << "\n"
              << "Last snapshot     : " << s.last_snapshot_path << "\n";
    return EXIT_SUCCESS;
  }

  if (cmd == "seal") {
    std::string reason = (idx < argc) ? argv[idx] : "manual_cli";
    std::string snap;
    if (!client.seal_snapshot(reason, &snap)) {
      std::cerr << "[flightrec-ctl] DCMD_FLIGHTREC_SEAL_SNAPSHOT failed\n";
      return EXIT_FAILURE;
    }
    std::cout << "Sealed crash-safe snapshot: " << snap << "\n";
    return EXIT_SUCCESS;
  }

  if (cmd == "fault") {
    if (idx + 1 >= argc) {
      print_usage(argv[0]);
      return EXIT_FAILURE;
    }
    std::string source = argv[idx];
    std::string reason = argv[idx + 1];
    if (!client.inject_fault(FLIGHTREC_FAULT_MANUAL_TRIGGER, 3, source, reason, true)) {
      std::cerr << "[flightrec-ctl] DCMD_FLIGHTREC_INJECT_FAULT failed\n";
      return EXIT_FAILURE;
    }
    std::cout << "Injected fault marker and sealed snapshot for source=" << source << "\n";
    return EXIT_SUCCESS;
  }

  print_usage(argv[0]);
  return EXIT_FAILURE;
}
