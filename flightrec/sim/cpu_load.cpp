// Medium-priority CPU hog for the priority-inversion measurement
// (scripts/measure_rt.sh). It spins one thread per CPU at SCHED_FIFO --prio, which
// sits between veh_ctrl (24) and anything that runs at a fixed lower priority.
// On QNX the recorder handles each message at its sender's priority, so the
// controller's logging is not stuck behind this load; on Linux the recorder's
// threads keep their own priority, and that is what the measurement shows.

#include <atomic>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <thread>
#include <vector>

#include <pthread.h>
#include "flightrec/cli.hpp"
#include <sched.h>

namespace {

std::atomic<bool> g_stop{false};
void on_sig(int) { g_stop.store(true); }

void print_usage(const char* prog) {
  std::cerr << "Usage: " << prog
            << " [--prio <prio>] [--threads <n>] [--duration-ms <ms>] [--require-rt]\n"
            << "  --prio         SCHED_FIFO priority of each spinning thread (default: 15)\n"
            << "  --threads      spinning threads (default: one per CPU)\n"
            << "  --duration-ms  stop after this long (default: 10000; the load never runs unbounded)\n"
            << "  --require-rt   exit 1 instead of spinning at normal priority when SCHED_FIFO is refused\n";
}

}  // namespace

int main(int argc, char** argv) {
  int prio = 15;
  int threads = static_cast<int>(std::thread::hardware_concurrency());
  int duration_ms = 10000;
  bool require_rt = false;
  for (int i = 1; i < argc; ++i) {
    const std::string a = argv[i];
    if (a == "--prio" && i + 1 < argc) {
      if (!flightrec::parse_option("cpu_load", a, argv[++i], 1, 255, prio)) return 2;
    } else if (a == "--threads" && i + 1 < argc) {
      if (!flightrec::parse_option("cpu_load", a, argv[++i], 1, 1024, threads)) return 2;
    } else if (a == "--duration-ms" && i + 1 < argc) {
      if (!flightrec::parse_option("cpu_load", a, argv[++i], 1, 600000, duration_ms)) return 2;
    }
    else if (a == "--require-rt") require_rt = true;
    else if (a == "-h" || a == "--help") { print_usage(argv[0]); return EXIT_SUCCESS; }
    else {
      std::cerr << "[cpu_load] Unknown option or missing value: " << a << "\n";
      print_usage(argv[0]);
      return 2;
    }
  }
  if (threads < 1) threads = 1;  // hardware_concurrency() may not know
  std::signal(SIGINT, on_sig);
  std::signal(SIGTERM, on_sig);

  // Set on the main thread first so every spinner inherits it, and so a refusal is
  // known before anything spins.
  struct sched_param sp {};
  sp.sched_priority = prio;
  const int rc = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
  if (rc != 0 && require_rt) {
    std::cerr << "[cpu_load] SCHED_FIFO " << prio << " refused: " << std::strerror(rc) << "\n";
    return EXIT_FAILURE;
  }
  std::cout << "[cpu_load] " << threads << " thread(s) spinning for " << duration_ms << " ms at "
            << (rc == 0 ? "SCHED_FIFO " + std::to_string(prio)
                        : "normal priority (SCHED_FIFO refused: " + std::string(std::strerror(rc)) + ")")
            << std::endl;

  const auto until = std::chrono::steady_clock::now() + std::chrono::milliseconds(duration_ms);
  std::vector<std::thread> spinners;
  for (int t = 0; t < threads; ++t) {
    spinners.emplace_back([until]() {
      volatile uint64_t n = 0;
      while (!g_stop.load(std::memory_order_relaxed) && std::chrono::steady_clock::now() < until) {
        n = n + 1;
      }
    });
  }
  for (auto& s : spinners) s.join();
  std::cout << "[cpu_load] done\n";
  return EXIT_SUCCESS;
}
