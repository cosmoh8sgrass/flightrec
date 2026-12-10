// Untrusted AI Trajectory Planner with deterministic fault-injection modes.
// Sends control commands via UDP to veh_ctrl AND logs every decision to
// /dev/flightrec. Supports scripted runaway, stall, crash (kill -9 / _exit),
// and full sequence modes for repeatable hackathon demos & automated tests.

#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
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
#include "flightrec/foxglove_schemas.hpp"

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

}  // namespace

int main(int argc, char** argv) {
  std::string device_path;
  std::string fault_mode = "sequence";  // none | runaway | stall | crash | sequence
  int fault_after_ms = 2000;
  int duration_ms = 6000;
  int udp_port = 15555;

  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--device" && i + 1 < argc) device_path = argv[++i];
    else if (a == "--fault-mode" && i + 1 < argc) fault_mode = argv[++i];
    else if (a == "--fault-after-ms" && i + 1 < argc) fault_after_ms = std::atoi(argv[++i]);
    else if (a == "--duration-ms" && i + 1 < argc) duration_ms = std::atoi(argv[++i]);
    else if (a == "--udp-port" && i + 1 < argc) udp_port = std::atoi(argv[++i]);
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
  client.register_client("ai_planner", FLIGHTREC_CRIT_UNTRUSTED_AI, 600);
  uint16_t cmd_schema = client.register_schema(
      flightrec::schemas::kPlannerCommandName, "jsonschema",
      flightrec::schemas::kPlannerCommandJson);
  uint16_t ch_cmd = client.register_channel("/planner/command", "json", cmd_schema);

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
      std::cerr << "[ai_planner] Simulating abrupt AI runtime crash (_exit(139), no unregister)!\n";
      // Abrupt termination without calling client.disconnect(true):
      // QNX kernel immediately delivers _PULSE_CODE_DISCONNECT to /dev/flightrec!
      std::fflush(stdout);
      std::fflush(stderr);
      _exit(139);
    } else if (fault_mode == "sequence") {
      if (elapsed >= fault_after_ms + 1500) {
        std::cerr << "[ai_planner] Sequence phase 3: fatal abrupt crash (_exit(139))!\n";
        std::fflush(stdout);
        std::fflush(stderr);
        _exit(139);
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

    std::this_thread::sleep_for(std::chrono::milliseconds(50));
  }

  ::close(ufd);
  client.disconnect(true);
  std::cout << "[ai_planner] Graceful exit.\n";
  return EXIT_SUCCESS;
}
