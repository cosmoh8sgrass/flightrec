// 3D Corridor & Obstacle Perception Publisher for Foxglove Studio 3D.
// Publishes road corridor markers and obstacle cylinders into /dev/flightrec.

#include <atomic>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>

#include "flightrec/client.hpp"
#include "flightrec/cli.hpp"
#include "flightrec/foxglove_schemas.hpp"

namespace {
std::atomic<bool> g_stop{false};
void on_sig(int) { g_stop.store(true); }
}  // namespace

int main(int argc, char** argv) {
  std::string device_path;
  int duration_ms = 0;

  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    if (a == "--device" && i + 1 < argc) device_path = argv[++i];
    else if (a == "--duration-ms" && i + 1 < argc) {
      if (!flightrec::parse_option("perception_sim", a, argv[++i], 0, 86400000, duration_ms)) return 2;
    }
    else {
      const bool help = a == "-h" || a == "--help";
      if (!help) std::cerr << "[perception_sim] Unknown option or missing value: " << a << "\n";
      std::cerr << "Usage: " << argv[0] << " [--device <path>] [--duration-ms <ms>]\n";
      return help ? EXIT_SUCCESS : 2;
    }
  }

  std::signal(SIGINT, on_sig);
  std::signal(SIGTERM, on_sig);

  flightrec::Client client;
  for (int attempt = 0; attempt < 30 && !g_stop.load(); ++attempt) {
    if (client.connect(device_path)) break;
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
  }
  if (!client.is_connected()) {
    std::cerr << "[perception_sim] Could not connect to /dev/flightrec\n";
    return EXIT_FAILURE;
  }

  if (!client.register_client("perception_sim", FLIGHTREC_CRIT_SENSOR, 2500)) {
    std::cerr << "[perception_sim] /dev/flightrec rejected the client registration\n";
    return EXIT_FAILURE;
  }
  uint16_t scene_schema = client.register_schema(
      flightrec::schemas::kFoxgloveSceneUpdateName, "jsonschema",
      flightrec::schemas::kFoxgloveSceneUpdateJson);
  uint16_t ch_obs = client.register_channel("/scene/obstacles", "json", scene_schema);
  if (ch_obs == 0) {
    std::cerr << "[perception_sim] Could not register /scene/obstacles with /dev/flightrec\n";
    return EXIT_FAILURE;
  }

  const auto start = std::chrono::steady_clock::now();
  uint32_t seq = 0;

  while (!g_stop.load()) {
    auto elapsed_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                          std::chrono::steady_clock::now() - start)
                          .count();
    if (duration_ms > 0 && elapsed_ms >= duration_ms) break;

    const uint64_t ts_ns = flightrec::realtime_now_ns();
    const uint64_t sec = ts_ns / 1000000000ULL;
    const uint64_t nsec = ts_ns % 1000000000ULL;
    const double ped_y = 4.0 + 1.5 * std::sin(static_cast<double>(seq) * 0.12);

    std::ostringstream oss;
    oss << std::fixed << std::setprecision(3)
        << "{\"deletions\":[],\"entities\":["
        << "{\"timestamp\":{\"sec\":" << sec << ",\"nsec\":" << nsec << "},"
        << "\"frame_id\":\"map\",\"id\":\"road_corridor\","
        << "\"lifetime\":{\"sec\":2,\"nsec\":0},\"frame_locked\":false,"
        << "\"metadata\":[],\"arrows\":[],"
        << "\"cubes\":["
        << "{\"pose\":{\"position\":{\"x\":45.0,\"y\":0.0,\"z\":-0.05},\"orientation\":{\"x\":0,\"y\":0,\"z\":0,\"w\":1}},"
        << "\"size\":{\"x\":110.0,\"y\":11.0,\"z\":0.08},\"color\":{\"r\":0.14,\"g\":0.17,\"b\":0.22,\"a\":0.95}},"
        << "{\"pose\":{\"position\":{\"x\":45.0,\"y\":-5.5,\"z\":0.4},\"orientation\":{\"x\":0,\"y\":0,\"z\":0,\"w\":1}},"
        << "\"size\":{\"x\":110.0,\"y\":0.3,\"z\":0.8},\"color\":{\"r\":0.35,\"g\":0.42,\"b\":0.52,\"a\":0.85}},"
        << "{\"pose\":{\"position\":{\"x\":45.0,\"y\":5.5,\"z\":0.4},\"orientation\":{\"x\":0,\"y\":0,\"z\":0,\"w\":1}},"
        << "\"size\":{\"x\":110.0,\"y\":0.3,\"z\":0.8},\"color\":{\"r\":0.35,\"g\":0.42,\"b\":0.52,\"a\":0.85}}"
        << "],"
        << "\"spheres\":[],\"cylinders\":[],\"lines\":[{\"type\":0,"
        << "\"pose\":{\"position\":{\"x\":0,\"y\":0,\"z\":0.02},\"orientation\":{\"x\":0,\"y\":0,\"z\":0,\"w\":1}},"
        << "\"thickness\":0.12,\"scale_invariant\":false,"
        << "\"points\":[{\"x\":-5.0,\"y\":0.0,\"z\":0.0},{\"x\":100.0,\"y\":0.0,\"z\":0.0}],"
        << "\"color\":{\"r\":0.95,\"g\":0.82,\"b\":0.25,\"a\":0.75},\"colors\":[],\"indices\":[]}],"
        << "\"triangles\":[],\"texts\":[],\"models\":[]},"
        << "{\"timestamp\":{\"sec\":" << sec << ",\"nsec\":" << nsec << "},"
        << "\"frame_id\":\"map\",\"id\":\"dynamic_obstacles\","
        << "\"lifetime\":{\"sec\":1,\"nsec\":0},\"frame_locked\":false,"
        << "\"metadata\":[],\"arrows\":[],\"cubes\":[],\"spheres\":[],"
        << "\"cylinders\":["
        << "{\"pose\":{\"position\":{\"x\":35.0,\"y\":" << ped_y << ",\"z\":0.9},\"orientation\":{\"x\":0,\"y\":0,\"z\":0,\"w\":1}},"
        << "\"size\":{\"x\":0.8,\"y\":0.8,\"z\":1.8},\"bottom_scale\":1.0,\"top_scale\":1.0,"
        << "\"color\":{\"r\":0.95,\"g\":0.35,\"b\":0.15,\"a\":0.95}},"
        << "{\"pose\":{\"position\":{\"x\":62.0,\"y\":-2.2,\"z\":0.7},\"orientation\":{\"x\":0,\"y\":0,\"z\":0,\"w\":1}},"
        << "\"size\":{\"x\":1.4,\"y\":1.4,\"z\":1.4},\"bottom_scale\":1.0,\"top_scale\":0.7,"
        << "\"color\":{\"r\":0.95,\"g\":0.78,\"b\":0.15,\"a\":0.9}}"
        << "],"
        << "\"lines\":[],\"triangles\":[],"
        << "\"texts\":[{\"pose\":{\"position\":{\"x\":35.0,\"y\":" << ped_y << ",\"z\":2.2},\"orientation\":{\"x\":0,\"y\":0,\"z\":0,\"w\":1}},"
        << "\"billboard\":true,\"font_size\":14,\"scale_invariant\":true,"
        << "\"color\":{\"r\":1.0,\"g\":0.55,\"b\":0.35,\"a\":1.0},\"text\":\"PEDESTRIAN (35m)\"}],"
        << "\"models\":[]}]}";

    client.publish_json(ch_obs, seq++, oss.str(), ts_ns);
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
  }

  client.disconnect(true);
  return EXIT_SUCCESS;
}
