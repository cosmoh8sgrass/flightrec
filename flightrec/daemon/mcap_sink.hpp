#pragma once

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <vector>

#include "flightrec/protocol.h"
#include "flightrec/ring_buffer.hpp"

namespace flightrec {

struct RegisteredSchema {
  uint16_t id = 0;
  std::string name;
  std::string encoding;
  std::string data;
};

struct RegisteredChannel {
  uint16_t id = 0;
  uint16_t schema_id = 0;
  std::string topic;
  std::string encoding;
};

struct SinkConfig {
  std::string output_dir = "/tmp/flightrec_recordings";
  std::string compression = "none";  // "none", "lz4", or "zstd"
  uint16_t live_tcp_port = 9876;     // 0 = disabled
  size_t ring_capacity = 1024;
  size_t pretrigger_slots = 1200;
  uint32_t posttrigger_ms = 0;       // Optional post-fault capture delay before sealing (e.g. 2200ms)
  int writer_rt_priority = 10;       // Lower than IPC handler thread on QNX
  // incident_*.mcap limits in output_dir; 0 = unlimited. A target's disk is small and a
  // looping fault would otherwise fill it, and then no later crash could be recorded.
  size_t max_snapshots = 0;
  uint64_t max_snapshot_bytes = 0;
  // The live file's open chunk reaches disk (write + fsync) when it is full or when its
  // oldest message is this old. On a quiet system a 64 KiB chunk can take minutes to
  // fill, and a power cut or a killed recorder loses all of it. 0 = only when full.
  uint32_t flush_ms = 500;
};

// Decoupled MCAP writer + pre-trigger black-box snapshotter + live TCP mirror.
class McapSink {
 public:
  explicit McapSink(const SinkConfig& cfg);
  ~McapSink();

  // Empty when `name` can be written by this build; otherwise why not. Without it,
  // a build lacking a codec writes uncompressed files still labelled with `name`.
  static std::string compression_problem(const std::string& name);

  bool start();
  void stop();

  // Schema & channel registration (thread-safe, idempotent by name/topic).
  uint16_t register_schema(const std::string& name,
                           const std::string& encoding,
                           const std::string& data);
  // 0 if schema_id is neither 0 (no schema) nor a registered schema: the MCAP writer
  // would refuse every message on such a channel.
  uint16_t register_channel(const std::string& topic,
                            const std::string& encoding,
                            uint16_t schema_id);
  bool has_channel(uint16_t channel_id) const;

  // Hot-path message ingestion (zero heap allocation via PreallocatedRingQueue).
  bool enqueue_message(uint16_t channel_id,
                       uint32_t sequence,
                       uint64_t log_time_ns,
                       uint64_t publish_time_ns,
                       const void* data,
                       uint32_t len);

  // Record a single hot-path IPC write duration sample (nanoseconds).
  void record_ipc_latency_ns(uint64_t duration_ns);

  // Helper to emit structured fault & Foxglove log records directly from daemon.
  void emit_fault_event(flightrec_fault_kind_t kind,
                        uint32_t severity,
                        const std::string& source,
                        int32_t pid,
                        const std::string& reason,
                        const std::string& snapshot_path);

  void emit_log(uint32_t level,
                const std::string& source,
                const std::string& message);

  // Seals a standalone, durable, CRC-verified incident .mcap containing the
  // rolling pre-fault context window + fault metadata without stopping main stream.
  std::string seal_snapshot(const std::string& reason);

  // Non-blocking async snapshot request executed on the lower-priority MCAP
  // writer thread so high-priority IPC / crash handlers never block on fsync().
  // When posttrigger_ms > 0, waits to capture post-fault recovery (e.g. safe stop)
  // before sealing the single self-contained incident .mcap.
  void request_async_snapshot(const std::string& reason);

  void fill_stats(flightrec_stats_t& out) const;
  std::string format_status_json(uint64_t active_clients,
                                 uint64_t crashed_clients,
                                 uint64_t throttled_messages) const;

  uint16_t fault_channel_id() const { return fault_channel_id_; }
  uint16_t log_channel_id() const { return log_channel_id_; }

 private:
  class Impl;
  std::unique_ptr<Impl> impl_;
  uint16_t fault_channel_id_ = 0;
  uint16_t log_channel_id_ = 0;
};

}  // namespace flightrec
