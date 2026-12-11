// Safety-critical vehicle kinematic controller (Simplex safety envelope).
// Receives untrusted AI velocity/steering commands over UDP, enforces strict
// physical & deadline bounds, and logs 3D Foxglove SceneUpdate + PoseInFrame +
// VehicleTelemetry directly to /dev/flightrec.

#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>

#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <pthread.h>
#include <sched.h>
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

constexpr uint32_t kAiCmdMagic = 0x4149434Du;  // 'AICM'
constexpr double kMaxSafeSpeedMps = 14.0;
constexpr double kMaxSafeSteerRad = 0.45;
constexpr double kMaxAccelMps2 = 4.5;
constexpr double kMaxDecelMps2 = 6.5;
constexpr double kAiDeadlineMs = 350.0;

void print_usage(const char* prog) {
  std::cerr << "Usage: " << prog
            << " [--device <path>] [--udp-port <port>] [--rt-prio <prio>] [--duration-ms <ms>]\n";
}

uint64_t steady_ms() {
  using namespace std::chrono;
  return static_cast<uint64_t>(
      duration_cast<milliseconds>(steady_clock::now().time_since_epoch())
          .count());
}

}  // namespace

int main(int argc, char** argv) {
  std::string device_path;
  int udp_port = 15555;
  int rt_prio = 24;
  int duration_ms = 0;  // 0 = run until SIGINT/SIGTERM

  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--device" && i + 1 < argc) device_path = argv[++i];
    else if (a == "--udp-port" && i + 1 < argc) udp_port = std::atoi(argv[++i]);
    else if (a == "--rt-prio" && i + 1 < argc) rt_prio = std::atoi(argv[++i]);
    else if (a == "--duration-ms" && i + 1 < argc) duration_ms = std::atoi(argv[++i]);
    else if (a == "-h" || a == "--help") { print_usage(argv[0]); return EXIT_SUCCESS; }
    else {
      std::cerr << "[veh_ctrl] Unknown option or missing value: " << a << "\n";
      print_usage(argv[0]);
      return 2;
    }
  }

  std::signal(SIGINT, on_sig);
  std::signal(SIGTERM, on_sig);

#if defined(__QNX__) || defined(__QNXNTO__)
  struct sched_param sp {};
  sp.sched_priority = rt_prio;
  (void)pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
#else
  (void)rt_prio;
#endif

  flightrec::Client client;
  for (int attempt = 0; attempt < 30 && !g_stop.load(); ++attempt) {
    if (client.connect(device_path)) break;
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
  }
  if (!client.is_connected()) {
    std::cerr << "[veh_ctrl] Could not connect to /dev/flightrec\n";
    return EXIT_FAILURE;
  }

  if (!client.register_client("veh_ctrl", FLIGHTREC_CRIT_SAFETY_CTRL, 2000)) {
    std::cerr << "[veh_ctrl] /dev/flightrec rejected the client registration\n";
    return EXIT_FAILURE;
  }
  uint16_t tf_schema = client.register_schema(
      flightrec::schemas::kFoxgloveFrameTransformName, "jsonschema",
      flightrec::schemas::kFoxgloveFrameTransformJson);
  uint16_t pose_schema = client.register_schema(
      flightrec::schemas::kFoxglovePoseInFrameName, "jsonschema",
      flightrec::schemas::kFoxglovePoseInFrameJson);
  uint16_t scene_schema = client.register_schema(
      flightrec::schemas::kFoxgloveSceneUpdateName, "jsonschema",
      flightrec::schemas::kFoxgloveSceneUpdateJson);
  uint16_t telem_schema = client.register_schema(
      flightrec::schemas::kVehicleTelemetryName, "jsonschema",
      flightrec::schemas::kVehicleTelemetryJson);

  uint16_t ch_tf = client.register_channel("/tf", "json", tf_schema);
  uint16_t ch_pose = client.register_channel("/vehicle/pose", "json", pose_schema);
  uint16_t ch_scene = client.register_channel("/scene/ego", "json", scene_schema);
  uint16_t ch_telem = client.register_channel("/vehicle/telemetry", "json", telem_schema);
  if (ch_tf == 0 || ch_pose == 0 || ch_scene == 0 || ch_telem == 0) {
    std::cerr << "[veh_ctrl] Could not register its channels with /dev/flightrec\n";
    return EXIT_FAILURE;
  }

  // Non-blocking UDP socket receiving commands from untrusted ai_planner.
  // No SO_REUSEADDR: on Linux it lets a second controller bind the same port and
  // take part of the commands; a taken port must be a startup error instead.
  int ufd = ::socket(AF_INET, SOCK_DGRAM, 0);
  if (ufd < 0) {
    std::perror("[veh_ctrl] UDP socket");
    return EXIT_FAILURE;
  }
  int flags = ::fcntl(ufd, F_GETFL, 0);
  ::fcntl(ufd, F_SETFL, flags | O_NONBLOCK);
  struct sockaddr_in addr {};
  addr.sin_family = AF_INET;
  addr.sin_addr.s_addr = htonl(INADDR_ANY);
  addr.sin_port = htons(static_cast<uint16_t>(udp_port));
  if (::bind(ufd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) < 0) {
    std::perror("[veh_ctrl] UDP bind");
    return EXIT_FAILURE;
  }

  // Vehicle kinematic state (bicycle model)
  double x = 0.0, y = 0.0, yaw = 0.0;
  double speed = 6.0;
  double steer = 0.0;
  double ai_cmd_speed = 6.0;
  double ai_cmd_steer = 0.0;
  double ai_latency_ms = 4.0;
  uint64_t last_ai_rx_ms = 0;
  bool ever_received_ai = false;
  bool breach_reported = false;
  bool fallback_reported = false;

  const uint64_t start_ms = steady_ms();
  uint32_t seq = 0;
  constexpr double dt = 0.05;  // 20 Hz control loop
  std::deque<std::pair<double, double>> trail;

  std::cout << "[veh_ctrl] Safety controller active (20 Hz, max_speed="
            << kMaxSafeSpeedMps << " m/s, ai_deadline=" << kAiDeadlineMs << " ms)\n";

  while (!g_stop.load()) {
    const uint64_t loop_start = steady_ms();
    if (duration_ms > 0 && static_cast<int>(loop_start - start_ms) >= duration_ms) {
      break;
    }

    // Drain latest UDP command from ai_planner (reject non-finite NaN/Inf payloads!)
    AiUdpCmd cmd {};
    while (::recv(ufd, &cmd, sizeof(cmd), 0) == static_cast<ssize_t>(sizeof(cmd))) {
      if (cmd.magic != kAiCmdMagic) continue;
      if (!std::isfinite(cmd.target_speed_mps) || !std::isfinite(cmd.target_steering_rad)) {
        if (!breach_reported) {
          breach_reported = true;
          client.inject_fault(
              FLIGHTREC_FAULT_ENVELOPE_BREACH, 3, "veh_ctrl",
              "Rejected non-finite (NaN/Inf) AI UDP command; holding safe state",
              true);
        }
        continue;
      }
      ai_cmd_speed = cmd.target_speed_mps;
      ai_cmd_steer = cmd.target_steering_rad;
      const uint64_t now_ns = flightrec::realtime_now_ns();
      ai_latency_ms = (now_ns >= cmd.sent_time_ns)
                          ? static_cast<double>(now_ns - cmd.sent_time_ns) / 1e6
                          : 1.0;
      last_ai_rx_ms = loop_start;
      ever_received_ai = true;
    }

    const double age_ms = ever_received_ai
                              ? static_cast<double>(loop_start - last_ai_rx_ms)
                              : 0.0;

    std::string safety_mode = "NOMINAL";
    bool clamped = false;
    double safe_target_speed = ai_cmd_speed;
    double safe_target_steer = ai_cmd_steer;

    // Nearest simulated static obstacle along track at (x=35, y=4)
    const double dx_obs = 35.0 - x;
    const double dy_obs = 4.0 - y;
    const double nearest_obs_m = std::sqrt(dx_obs * dx_obs + dy_obs * dy_obs);

    if (ever_received_ai && age_ms > kAiDeadlineMs) {
      // AI planner stalled or crashed -> deterministic safe-stop fallback!
      safety_mode = "SAFE_STOP_FALLBACK";
      safe_target_speed = 0.0;
      safe_target_steer = 0.0;
      clamped = true;
      if (!fallback_reported) {
        fallback_reported = true;
        client.inject_fault(
            FLIGHTREC_FAULT_HEARTBEAT_TIMEOUT, 4, "veh_ctrl",
            "AI planner missed 350ms control deadline — engaged deterministic SAFE_STOP_FALLBACK",
            true);
      }
    } else if (ai_cmd_speed > kMaxSafeSpeedMps || ai_cmd_speed < -2.0 ||
               std::fabs(ai_cmd_steer) > kMaxSafeSteerRad) {
      // Rogue / hallucinated AI command -> clamp inside verified kinematic envelope!
      safety_mode = "ENVELOPE_CLAMP";
      safe_target_speed = std::max(0.0, std::min(kMaxSafeSpeedMps, ai_cmd_speed));
      safe_target_steer = std::max(-kMaxSafeSteerRad, std::min(kMaxSafeSteerRad, ai_cmd_steer));
      clamped = true;
      if (!breach_reported) {
        breach_reported = true;
        std::ostringstream reason;
        reason << std::fixed << std::setprecision(1)
               << "Rejected unsafe AI command (speed=" << ai_cmd_speed
               << " m/s > limit " << kMaxSafeSpeedMps
               << " m/s, steer=" << ai_cmd_steer << " rad); clamped safely";
        client.inject_fault(FLIGHTREC_FAULT_ENVELOPE_BREACH, 3, "veh_ctrl",
                            reason.str(), true);
      }
    } else {
      breach_reported = false;
      fallback_reported = false;
    }

    // Apply bounded acceleration / deceleration dynamics
    double delta_v = safe_target_speed - speed;
    if (delta_v > kMaxAccelMps2 * dt) delta_v = kMaxAccelMps2 * dt;
    if (delta_v < -kMaxDecelMps2 * dt) delta_v = -kMaxDecelMps2 * dt;
    speed = std::max(0.0, speed + delta_v);
    steer = safe_target_steer;

    // Integrate bicycle kinematics (wheelbase L = 2.7 m)
    constexpr double L = 2.7;
    x += speed * std::cos(yaw) * dt;
    y += speed * std::sin(yaw) * dt;
    yaw += (speed / L) * std::tan(steer) * dt;
    trail.emplace_back(x, y);
    if (trail.size() > 80) trail.pop_front();

    const uint64_t ts_ns = flightrec::realtime_now_ns();
    const uint64_t sec = ts_ns / 1000000000ULL;
    const uint64_t nsec = ts_ns % 1000000000ULL;
    const double qz = std::sin(yaw * 0.5);
    const double qw = std::cos(yaw * 0.5);

    // 0. Publish /tf (foxglove.FrameTransform: map -> base_link for 3D camera follow)
    {
      std::ostringstream oss;
      oss << std::fixed << std::setprecision(4)
          << "{"
          << "\"timestamp\":{\"sec\":" << sec << ",\"nsec\":" << nsec << "},"
          << "\"parent_frame_id\":\"map\","
          << "\"child_frame_id\":\"base_link\","
          << "\"translation\":{\"x\":" << x << ",\"y\":" << y << ",\"z\":0.0},"
          << "\"rotation\":{\"x\":0.0,\"y\":0.0,\"z\":" << qz << ",\"w\":" << qw << "}"
          << "}";
      client.publish_json(ch_tf, seq, oss.str(), ts_ns);
    }

    // 1. Publish /vehicle/telemetry
    {
      std::ostringstream oss;
      oss << std::fixed << std::setprecision(4)
          << "{"
          << "\"timestamp_ns\":" << ts_ns << ","
          << "\"x_m\":" << x << ","
          << "\"y_m\":" << y << ","
          << "\"heading_rad\":" << yaw << ","
          << "\"speed_mps\":" << speed << ","
          << "\"ai_cmd_speed_mps\":" << ai_cmd_speed << ","
          << "\"safe_cmd_speed_mps\":" << safe_target_speed << ","
          << "\"steering_rad\":" << steer << ","
          << "\"ai_latency_ms\":" << (ever_received_ai ? std::max(ai_latency_ms, age_ms) : 0.0) << ","
          << "\"safety_mode\":\"" << safety_mode << "\","
          << "\"envelope_clamped\":" << (clamped ? "true" : "false") << ","
          << "\"nearest_obstacle_m\":" << nearest_obs_m
          << "}";
      client.publish_json(ch_telem, seq, oss.str(), ts_ns);
    }

    // 2. Publish /vehicle/pose (foxglove.PoseInFrame)
    {
      std::ostringstream oss;
      oss << std::fixed << std::setprecision(4)
          << "{"
          << "\"timestamp\":{\"sec\":" << sec << ",\"nsec\":" << nsec << "},"
          << "\"frame_id\":\"map\","
          << "\"pose\":{"
          << "\"position\":{\"x\":" << x << ",\"y\":" << y << ",\"z\":0.75},"
          << "\"orientation\":{\"x\":0.0,\"y\":0.0,\"z\":" << qz << ",\"w\":" << qw << "}"
          << "}}";
      client.publish_json(ch_pose, seq, oss.str(), ts_ns);
    }

    // 3. Publish /scene/ego (complete Foxglove SceneEntity with 3D chassis, cabin,
    //    velocity arrow, trajectory LINE_STRIP, and billboard HUD text)
    {
      double r = 0.12, g = 0.85, b = 0.45;  // NOMINAL emerald
      if (safety_mode == "ENVELOPE_CLAMP") {
        r = 0.98; g = 0.68; b = 0.12;       // AMBER
      } else if (safety_mode == "SAFE_STOP_FALLBACK") {
        r = 0.95; g = 0.18; b = 0.22;       // CRIMSON
      }
      const double arrow_len = std::max(0.4, speed * 0.35);
      std::ostringstream oss;
      oss << std::fixed << std::setprecision(4)
          << "{\"deletions\":[],\"entities\":[{"
          << "\"timestamp\":{\"sec\":" << sec << ",\"nsec\":" << nsec << "},"
          << "\"frame_id\":\"map\",\"id\":\"ego_vehicle\","
          << "\"lifetime\":{\"sec\":1,\"nsec\":0},\"frame_locked\":false,"
          << "\"metadata\":[{\"key\":\"safety_mode\",\"value\":\"" << safety_mode << "\"}],"
          << "\"arrows\":[{"
          << "\"pose\":{\"position\":{\"x\":" << x << ",\"y\":" << y << ",\"z\":1.55},"
          << "\"orientation\":{\"x\":0.0,\"y\":0.0,\"z\":" << qz << ",\"w\":" << qw << "}},"
          << "\"shaft_length\":" << arrow_len << ",\"shaft_diameter\":0.16,"
          << "\"head_length\":0.45,\"head_diameter\":0.36,"
          << "\"color\":{\"r\":" << r << ",\"g\":" << g << ",\"b\":" << b << ",\"a\":0.95}"
          << "}],"
          << "\"cubes\":[{"
          << "\"pose\":{\"position\":{\"x\":" << x << ",\"y\":" << y << ",\"z\":0.65},"
          << "\"orientation\":{\"x\":0.0,\"y\":0.0,\"z\":" << qz << ",\"w\":" << qw << "}},"
          << "\"size\":{\"x\":4.4,\"y\":1.9,\"z\":1.1},"
          << "\"color\":{\"r\":" << r << ",\"g\":" << g << ",\"b\":" << b << ",\"a\":0.92}"
          << "},{"
          << "\"pose\":{\"position\":{\"x\":" << (x - 0.3 * std::cos(yaw))
          << ",\"y\":" << (y - 0.3 * std::sin(yaw)) << ",\"z\":1.35},"
          << "\"orientation\":{\"x\":0.0,\"y\":0.0,\"z\":" << qz << ",\"w\":" << qw << "}},"
          << "\"size\":{\"x\":2.1,\"y\":1.6,\"z\":0.6},"
          << "\"color\":{\"r\":0.15,\"g\":0.22,\"b\":0.34,\"a\":0.95}"
          << "}],"
          << "\"spheres\":[],"
          << "\"cylinders\":[],"
          << "\"lines\":[{"
          << "\"type\":0,"
          << "\"pose\":{\"position\":{\"x\":0.0,\"y\":0.0,\"z\":0.08},\"orientation\":{\"x\":0.0,\"y\":0.0,\"z\":0.0,\"w\":1.0}},"
          << "\"thickness\":0.25,\"scale_invariant\":false,"
          << "\"points\":[";
      for (size_t i = 0; i < trail.size(); ++i) {
        if (i > 0) oss << ",";
        oss << "{\"x\":" << trail[i].first << ",\"y\":" << trail[i].second << ",\"z\":0.0}";
      }
      oss << "],"
          << "\"color\":{\"r\":" << r << ",\"g\":" << g << ",\"b\":" << b << ",\"a\":0.85},"
          << "\"colors\":[],\"indices\":[]"
          << "}],"
          << "\"triangles\":[],"
          << "\"texts\":[{"
          << "\"pose\":{\"position\":{\"x\":" << x << ",\"y\":" << y << ",\"z\":2.45},"
          << "\"orientation\":{\"x\":0.0,\"y\":0.0,\"z\":0.0,\"w\":1.0}},"
          << "\"billboard\":true,\"font_size\":16,\"scale_invariant\":true,"
          << "\"color\":{\"r\":1.0,\"g\":1.0,\"b\":1.0,\"a\":1.0},"
          << "\"text\":\"" << safety_mode << " (" << std::setprecision(1) << speed << " m/s)\""
          << "}],"
          << "\"models\":[]"
          << "}]}";
      client.publish_json(ch_scene, seq, oss.str(), ts_ns);
    }

    ++seq;
    const uint64_t elapsed = steady_ms() - loop_start;
    if (elapsed < 50) {
      std::this_thread::sleep_for(std::chrono::milliseconds(50 - elapsed));
    }
  }

  ::close(ufd);
  client.disconnect(true);
  std::cout << "[veh_ctrl] Graceful shutdown after " << seq << " ticks.\n";
  return EXIT_SUCCESS;
}
