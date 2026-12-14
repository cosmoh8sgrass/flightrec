#define MCAP_IMPLEMENTATION
#include <mcap/writer.hpp>

#include "mcap_sink.hpp"
#include "flightrec/foxglove_schemas.hpp"

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iomanip>
#include <iostream>
#include <optional>
#include <sstream>

#include <arpa/inet.h>
#include <deque>
#include <dirent.h>
#include <fcntl.h>
#include <functional>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>

#if defined(__QNX__) || defined(__QNXNTO__)
#include <sys/neutrino.h>
#include <sys/syspage.h>
#endif

namespace flightrec {

namespace {

uint64_t wall_now_ns() {
  using namespace std::chrono;
  return static_cast<uint64_t>(
      duration_cast<nanoseconds>(system_clock::now().time_since_epoch())
          .count());
}

std::string json_escape(const std::string& s) {
  std::string out;
  out.reserve(s.size() + 8);
  for (char c : s) {
    switch (c) {
      case '"':  out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\n': out += "\\n";  break;
      case '\r': out += "\\r";  break;
      case '\t': out += "\\t";  break;
      default:
        if (static_cast<unsigned char>(c) < 0x20) {
          char buf[8];
          std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(c));
          out += buf;
        } else {
          out.push_back(c);
        }
    }
  }
  return out;
}

// Lets host tools pick the matching cross addr2line for unsymbolized QNX stacks.
#if defined(__aarch64__)
constexpr const char* kTargetArch = "aarch64le";
#elif defined(__x86_64__)
constexpr const char* kTargetArch = "x86_64";
#else
constexpr const char* kTargetArch = "unknown";
#endif

std::string sanitize_tag(const std::string& s) {
  std::string out;
  for (char c : s) {
    if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
        (c >= '0' && c <= '9') || c == '-' || c == '_') {
      out.push_back(c);
    } else if (c == ' ' || c == '/' || c == ':') {
      out.push_back('_');
    }
    if (out.size() >= 48) break;
  }
  return out.empty() ? "snapshot" : out;
}

const char* fault_kind_str(flightrec_fault_kind_t kind) {
  switch (kind) {
    case FLIGHTREC_FAULT_KERNEL_DISCONNECT: return "KERNEL_DISCONNECT";
    case FLIGHTREC_FAULT_HEARTBEAT_TIMEOUT: return "HEARTBEAT_TIMEOUT";
    case FLIGHTREC_FAULT_ENVELOPE_BREACH:   return "ENVELOPE_BREACH";
    case FLIGHTREC_FAULT_MANUAL_TRIGGER:    return "MANUAL_TRIGGER";
    case FLIGHTREC_FAULT_SANITIZER:         return "SANITIZER";
    default:                               return "NONE";
  }
}

void ensure_dir(const std::string& path) {
  std::string cur;
  for (size_t i = 0; i < path.size(); ++i) {
    cur.push_back(path[i]);
    if (path[i] == '/' && cur.size() > 1) {
      ::mkdir(cur.c_str(), 0755);
    }
  }
  if (!cur.empty()) {
    ::mkdir(cur.c_str(), 0755);
  }
}

// Crash-safe POSIX IWritable that uses write() + fsync() on flush/end so
// sealed QNX black-box .mcap recordings survive power loss or hard resets.
// A failed write (disk full, file size limit) is reported once and remembered:
// a black box that silently stops recording is worse than one that says so.
class DurableFileWriter final : public mcap::IWritable {
 public:
  ~DurableFileWriter() override { end(); }

  // exclusive: fail with EEXIST instead of truncating an existing file.
  mcap::Status open(const std::string& path, bool exclusive = false) {
    end();
    path_ = path;
    error_ = 0;
    write_failed_ = false;
    size_ = 0;
    const int flags = O_WRONLY | O_CREAT | (exclusive ? O_EXCL : O_TRUNC);
    fd_ = ::open(path.c_str(), flags, 0644);
    if (fd_ < 0) {
      error_ = errno;
      return mcap::Status(mcap::StatusCode::OpenFailed,
                          "open(" + path + ") failed: " + std::strerror(error_));
    }
    return mcap::StatusCode::Success;
  }

  void handleWrite(const std::byte* data, uint64_t size) override {
    // After a failed write the file has a gap; later bytes would only hide where it is.
    if (fd_ < 0 || write_failed_ || size == 0) return;
    const auto* ptr = reinterpret_cast<const uint8_t*>(data);
    uint64_t remaining = size;
    while (remaining > 0) {
      ssize_t n = ::write(fd_, ptr, static_cast<size_t>(remaining));
      if (n < 0 && errno == EINTR) continue;
      if (n <= 0) {
        write_failed_ = true;
        fail(n < 0 ? errno : ENOSPC, "write");
        return;
      }
      ptr += n;
      remaining -= static_cast<uint64_t>(n);
      size_ += static_cast<uint64_t>(n);
    }
  }

  void flush() override {
    if (fd_ >= 0) sync();
  }

  void end() override {
    if (fd_ >= 0) {
      sync();
      if (::close(fd_) != 0) fail(errno, "close");
      fd_ = -1;
    }
  }

  uint64_t size() const override { return size_; }

  // 0, or the errno of the first failed open/write/fsync/close.
  int error() const { return error_; }

 private:
  void sync() {
    // Some filesystems (e.g. RAM-backed ones) cannot sync; that is not data loss.
    if (::fsync(fd_) != 0 && errno != EINVAL && errno != ENOTSUP && errno != ENOSYS) {
      fail(errno, "fsync");
    }
  }

  void fail(int err, const char* op) {
    if (error_ != 0) return;
    error_ = err;
    std::cerr << "[flightrec] ERROR: " << op << "(" << path_ << ") failed: " << std::strerror(err)
              << "; recording is incomplete after byte " << size_ << "\n";
  }

  int fd_ = -1;
  uint64_t size_ = 0;
  std::string path_;
  int error_ = 0;
  bool write_failed_ = false;
};

bool lz4_built_in() {
#if defined(MCAP_COMPRESSION_NO_LZ4)
  return false;
#else
  return true;
#endif
}

bool zstd_built_in() {
#if defined(MCAP_COMPRESSION_NO_ZSTD)
  return false;
#else
  return true;
#endif
}

// Makes a rename in `dir` survive a power cut. Filesystems that cannot sync a
// directory have nothing to lose by skipping it.
void sync_dir(const std::string& dir) {
  const int fd = ::open(dir.c_str(), O_RDONLY);
  if (fd < 0) return;
  (void)::fsync(fd);
  ::close(fd);
}

struct SnapshotFile {
  uint64_t seq = 0;
  std::string name;
  uint64_t bytes = 0;
};

// incident_<seq>_<reason>.mcap files in `dir`, oldest (lowest seq) first.
std::vector<SnapshotFile> list_snapshots(const std::string& dir) {
  std::vector<SnapshotFile> out;
  DIR* d = ::opendir(dir.c_str());
  if (d == nullptr) return out;
  static const std::string kPrefix = "incident_";
  while (const struct dirent* e = ::readdir(d)) {
    const std::string name = e->d_name;
    if (name.compare(0, kPrefix.size(), kPrefix) != 0 || name.size() < kPrefix.size() + 6 ||
        name.compare(name.size() - 5, 5, ".mcap") != 0) {
      continue;
    }
    const char* digits = name.c_str() + kPrefix.size();
    char* end = nullptr;
    const unsigned long long seq = std::strtoull(digits, &end, 10);
    if (end == digits) continue;
    struct stat st {};
    if (::stat((dir + "/" + name).c_str(), &st) != 0 || !S_ISREG(st.st_mode)) continue;
    out.push_back({seq, name, static_cast<uint64_t>(st.st_size)});
  }
  ::closedir(d);
  std::sort(out.begin(), out.end(), [](const SnapshotFile& a, const SnapshotFile& b) {
    return a.seq != b.seq ? a.seq < b.seq : a.name < b.name;
  });
  return out;
}

bool is_crash_snapshot(const std::string& name) {
  const size_t sep = name.find('_', std::strlen("incident_"));
  return sep != std::string::npos && name.compare(sep + 1, 6, "crash_") == 0;
}

mcap::Compression resolve_compression(const std::string& name) {
#if !defined(MCAP_COMPRESSION_NO_ZSTD)
  if (name == "zstd") return mcap::Compression::Zstd;
#endif
#if !defined(MCAP_COMPRESSION_NO_LZ4)
  if (name == "lz4") return mcap::Compression::Lz4;
#endif
  (void)name;
  return mcap::Compression::None;
}

}  // namespace

class McapSink::Impl {
 public:
  explicit Impl(const SinkConfig& cfg)
      : cfg_(cfg),
        queue_(cfg.ring_capacity),
        history_(cfg.pretrigger_slots) {
#if defined(__QNX__) || defined(__QNXNTO__)
    cycles_per_sec_ = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
#else
    cycles_per_sec_ = 1000000000ULL;
#endif
  }

  bool start() {
    ensure_dir(cfg_.output_dir);
    // Continue after an earlier run's snapshots: once the limit deletes the lowest
    // numbers, restarting at 1 would make the newest file look like the oldest.
    const auto existing = list_snapshots(cfg_.output_dir);
    if (!existing.empty()) next_snapshot_seq_.store(existing.back().seq);

    // The name has one-second resolution; a daemon restarted within that second
    // must not truncate the recording the previous one just sealed.
    const std::string stem =
        cfg_.output_dir + "/flightrec_live_" + std::to_string(wall_now_ns() / 1000000000ULL);
    mcap::Status st;
    for (int n = 1; n < 1000; ++n) {
      active_path_ = n == 1 ? stem + ".mcap" : stem + "_" + std::to_string(n) + ".mcap";
      st = durable_writer_.open(active_path_, /*exclusive=*/true);
      if (st.ok() || durable_writer_.error() != EEXIST) break;
    }

    auto opts = make_writer_options();
    if (!st.ok()) {
      std::cerr << "[flightrec] Failed to open live MCAP: " << st.message << "\n";
      return false;
    }
    writer_.open(durable_writer_, opts);

    // Stamp QNX system provenance into continuous MCAP metadata
    mcap::Metadata meta;
    meta.name = "qnx.flightrec.session";
#if defined(__QNX__) || defined(__QNXNTO__)
    meta.metadata["os"] = "QNX Neutrino RTOS 8.0";
    meta.metadata["num_cpu"] = std::to_string(_syspage_ptr->num_cpu);
#else
    meta.metadata["os"] = "Linux (host verification build)";
#endif
    meta.metadata["arch"] = kTargetArch;
    meta.metadata["cycles_per_sec"] = std::to_string(cycles_per_sec_);
    meta.metadata["compression"] = cfg_.compression;
    meta.metadata["library"] = "qnx-mcap/1.0";
    (void)writer_.write(meta);

    if (cfg_.live_tcp_port > 0) {
      start_live_tcp_server();
    }

    running_.store(true, std::memory_order_release);
    writer_thread_ = std::thread([this]() { writer_loop(); });
    return true;
  }

  void stop() {
    if (!running_.exchange(false)) {
      return;
    }
    cv_.notify_all();
    if (writer_thread_.joinable()) {
      writer_thread_.join();
    }
    stop_live_tcp_server();

    // Flush any remaining queued records and ALL pending async snapshots (even delayed ones)
    drain_once();
    process_pending_snapshots(true);
    {
      std::lock_guard<std::mutex> lock(writer_mu_);
      writer_.close();
      durable_writer_.end();
      bytes_written_.store(durable_writer_.size(), std::memory_order_relaxed);
    }
  }

  uint16_t register_schema(const std::string& name,
                           const std::string& encoding,
                           const std::string& data) {
    std::lock_guard<std::mutex> lock(registry_mu_);
    for (const auto& kv : schemas_) {
      if (kv.second.name == name && kv.second.encoding == encoding) {
        return kv.first;
      }
    }
    uint16_t id = next_schema_id_++;
    RegisteredSchema s{id, name, encoding, data};
    schemas_[id] = s;

    {
      std::lock_guard<std::mutex> wlock(writer_mu_);
      mcap::Schema ms(name, encoding, data);
      ms.id = id;
      writer_.addSchema(ms);
      // Keep internal IDs synchronized with McapWriter's assigned ID
      if (ms.id != id) {
        schemas_.erase(id);
        s.id = ms.id;
        schemas_[ms.id] = s;
        id = ms.id;
        next_schema_id_ = std::max<uint16_t>(next_schema_id_, static_cast<uint16_t>(id + 1));
      }
    }
    broadcast_schema_live(s);
    return id;
  }

  uint16_t register_channel(const std::string& topic,
                            const std::string& encoding,
                            uint16_t schema_id) {
    std::lock_guard<std::mutex> lock(registry_mu_);
    if (schema_id != 0 && schemas_.find(schema_id) == schemas_.end()) return 0;
    for (const auto& kv : channels_) {
      if (kv.second.topic == topic) {
        return kv.first;
      }
    }
    uint16_t id = next_channel_id_++;
    RegisteredChannel c{id, schema_id, topic, encoding};
    channels_[id] = c;

    {
      std::lock_guard<std::mutex> wlock(writer_mu_);
      mcap::Channel mc(topic, encoding, schema_id);
      mc.id = id;
      writer_.addChannel(mc);
      if (mc.id != id) {
        channels_.erase(id);
        c.id = mc.id;
        channels_[mc.id] = c;
        id = mc.id;
        next_channel_id_ = std::max<uint16_t>(next_channel_id_, static_cast<uint16_t>(id + 1));
      }
    }
    broadcast_channel_live(c);
    return id;
  }

  bool has_channel(uint16_t channel_id) const {
    std::lock_guard<std::mutex> lock(registry_mu_);
    return channels_.find(channel_id) != channels_.end();
  }

  bool enqueue_message(uint16_t channel_id,
                       uint32_t sequence,
                       uint64_t log_time_ns,
                       uint64_t publish_time_ns,
                       const void* data,
                       uint32_t len) {
    if (log_time_ns == 0) {
      log_time_ns = wall_now_ns();
    }
    if (publish_time_ns == 0) {
      publish_time_ns = log_time_ns;
    }
    messages_ingested_.fetch_add(1, std::memory_order_relaxed);
    bool ok = queue_.push(channel_id, sequence, log_time_ns, publish_time_ns, data, len);
    cv_.notify_one();
    return ok;
  }

  void record_ipc_latency_ns(uint64_t duration_ns) {
    std::lock_guard<std::mutex> lock(lat_mu_);
    lat_samples_[lat_idx_] = duration_ns;
    lat_idx_ = (lat_idx_ + 1) % kLatWindow;
    if (lat_count_ < kLatWindow) ++lat_count_;
    if (duration_ns > lat_max_ns_) lat_max_ns_ = duration_ns;
  }

  void increment_fault_count() {
    fault_events_.fetch_add(1, std::memory_order_relaxed);
  }

  void request_async_snapshot(const std::string& reason) {
    const uint64_t now_ms = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now().time_since_epoch())
            .count());
    const uint64_t due_ms = now_ms + cfg_.posttrigger_ms;
    // A request like one still waiting is already covered by it: the history it seals
    // runs past this trigger. Without merging, a client that faults in a loop queues
    // one full-history copy and one file per fault.
    size_t waiting = 0;
    bool dropped = false;
    {
      std::lock_guard<std::mutex> lock(snap_req_mu_);
      auto same = std::find_if(pending_snapshots_.begin(), pending_snapshots_.end(),
                               [&](const PendingSnapshot& p) { return p.reason == reason; });
      if (same != pending_snapshots_.end()) {
        ++same->triggers;
      } else if (pending_snapshots_.size() >= kMaxPendingSnapshots) {
        dropped = true;
        waiting = pending_snapshots_.size();
      } else {
        pending_snapshots_.push_back(PendingSnapshot{reason, due_ms, 1});
      }
    }
    if (dropped) {
      std::cerr << "[flightrec] WARNING: " << waiting
                << " snapshots already waiting; not sealing one for '" << reason << "'\n";
      return;
    }
    cv_.notify_one();
  }

  void process_pending_snapshots(bool force_all = false) {
    const uint64_t now_ms = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now().time_since_epoch())
            .count());
    while (true) {
      std::string reason;
      uint32_t triggers = 1;
      {
        std::lock_guard<std::mutex> lock(snap_req_mu_);
        auto it = pending_snapshots_.begin();
        while (it != pending_snapshots_.end() && !force_all && it->due_ms > now_ms) {
          ++it;
        }
        if (it == pending_snapshots_.end()) break;
        reason = std::move(it->reason);
        triggers = it->triggers;
        pending_snapshots_.erase(it);
      }
      (void)seal_snapshot(reason, triggers);
    }
  }

  // triggers: how many requests this snapshot answers (see request_async_snapshot).
  std::string seal_snapshot(const std::string& reason, uint32_t triggers = 1) {
    // First drain pending ring records so the triggering fault/pre-crash frames are captured
    drain_once();

    // Copy registries and rolling history under minimal lock duration
    std::vector<RegisteredSchema> schema_list;
    std::vector<RegisteredChannel> channel_list;
    {
      std::lock_guard<std::mutex> lock(registry_mu_);
      for (const auto& kv : schemas_) schema_list.push_back(kv.second);
      for (const auto& kv : channels_) channel_list.push_back(kv.second);
    }
    std::sort(schema_list.begin(), schema_list.end(),
              [](const auto& a, const auto& b) { return a.id < b.id; });
    std::sort(channel_list.begin(), channel_list.end(),
              [](const auto& a, const auto& b) { return a.id < b.id; });

    auto records = history_.snapshot();

    // A daemon restarted into the same --out-dir counts from 1 again; skip names
    // that exist so an earlier incident is never truncated. The file is written as
    // <name>.partial and renamed once complete: a seal cut short by a full disk, a kill
    // or a power cut must not leave a file that passes for a sealed incident.
    DurableFileWriter snap_file;
    std::string snap_path, tmp_path;
    uint64_t seq = 0;
    mcap::Status st(mcap::StatusCode::OpenFailed, "no free incident_ file name");
    for (int attempt = 0; attempt < 10000; ++attempt) {
      seq = next_snapshot_seq_.fetch_add(1, std::memory_order_relaxed) + 1;
      std::ostringstream fname;
      fname << cfg_.output_dir << "/incident_" << std::setw(3) << std::setfill('0')
            << seq << "_" << sanitize_tag(reason) << ".mcap";
      snap_path = fname.str();
      tmp_path = snap_path + ".partial";
      struct stat existing {};
      if (::stat(snap_path.c_str(), &existing) == 0) continue;
      st = snap_file.open(tmp_path, /*exclusive=*/true);
      if (st.ok() || snap_file.error() != EEXIST) break;
    }
    if (!st.ok()) {
      std::cerr << "[flightrec] ERROR: could not create snapshot: " << st.message << "\n";
      return "";
    }

    mcap::McapWriter snap_writer;
    snap_writer.open(snap_file, make_writer_options());

    std::unordered_map<uint16_t, uint16_t> schema_remap;
    for (const auto& s : schema_list) {
      mcap::Schema ms(s.name, s.encoding, s.data);
      snap_writer.addSchema(ms);
      schema_remap[s.id] = ms.id;
    }

    std::unordered_map<uint16_t, uint16_t> chan_remap;
    for (const auto& c : channel_list) {
      auto it = schema_remap.find(c.schema_id);
      uint16_t mapped_schema = (it != schema_remap.end()) ? it->second : 0;
      mcap::Channel mc(c.topic, c.encoding, mapped_schema);
      snap_writer.addChannel(mc);
      chan_remap[c.id] = mc.id;
    }

    for (const auto& rec : records) {
      auto it = chan_remap.find(rec.channel_id);
      if (it == chan_remap.end()) continue;
      mcap::Message msg;
      msg.channelId = it->second;
      msg.sequence = rec.sequence;
      msg.logTime = rec.log_time_ns;
      msg.publishTime = rec.publish_time_ns;
      msg.data = reinterpret_cast<const std::byte*>(rec.payload);
      msg.dataSize = rec.payload_len;
      (void)snap_writer.write(msg);
    }

    mcap::Metadata meta;
    meta.name = "qnx.flightrec.incident";
    meta.metadata["trigger_reason"] = reason;
    meta.metadata["snapshot_seq"] = std::to_string(seq);
    meta.metadata["records_captured"] = std::to_string(records.size());
    meta.metadata["triggers"] = std::to_string(triggers);
    meta.metadata["sealed_at_ns"] = std::to_string(wall_now_ns());
    meta.metadata["arch"] = kTargetArch;
#if defined(__QNX__) || defined(__QNXNTO__)
    meta.metadata["platform"] = "QNX OS 8.0";
#else
    meta.metadata["platform"] = "Linux Host Verification";
#endif
    (void)snap_writer.write(meta);

    snap_writer.close();
    snap_file.end();  // Guaranteed fsync()
    if (snap_file.error() != 0) {
      // The partial file stays for forensics, but callers must not report it as sealed.
      std::cerr << "[flightrec] ERROR: snapshot is incomplete; kept as " << tmp_path << "\n";
      return "";
    }
    if (::rename(tmp_path.c_str(), snap_path.c_str()) != 0) {
      std::cerr << "[flightrec] ERROR: rename(" << tmp_path << ") failed: "
                << std::strerror(errno) << "\n";
      return "";
    }
    sync_dir(cfg_.output_dir);
    snapshots_sealed_.fetch_add(1, std::memory_order_relaxed);

    {
      std::lock_guard<std::mutex> lock(path_mu_);
      last_snapshot_path_ = snap_path;
    }
    std::cout << "[flightrec] Sealed crash-safe MCAP snapshot (" << records.size()
              << " records, " << snap_file.size() << " bytes): " << snap_path << "\n";
    enforce_snapshot_limits(snap_path);
    return snap_path;
  }

  void set_log_callback(std::function<void(const std::string&)> cb) { log_cb_ = std::move(cb); }

  // Deletes the oldest incident files until the limits hold. The file just sealed and
  // the newest crash snapshot always stay, so rotation never loses the last crash.
  void enforce_snapshot_limits(const std::string& just_sealed) {
    if (cfg_.max_snapshots == 0 && cfg_.max_snapshot_bytes == 0) return;
    std::lock_guard<std::mutex> lock(retention_mu_);
    const auto snaps = list_snapshots(cfg_.output_dir);
    const std::string sealed_name = just_sealed.substr(just_sealed.rfind('/') + 1);
    std::string newest_crash;
    uint64_t total = 0;
    for (const auto& s : snaps) {
      if (is_crash_snapshot(s.name)) newest_crash = s.name;
      total += s.bytes;
    }
    size_t count = snaps.size();
    for (const auto& s : snaps) {
      const bool over = (cfg_.max_snapshots > 0 && count > cfg_.max_snapshots) ||
                        (cfg_.max_snapshot_bytes > 0 && total > cfg_.max_snapshot_bytes);
      if (!over) break;
      if (s.name == sealed_name || s.name == newest_crash) continue;
      const std::string path = cfg_.output_dir + "/" + s.name;
      if (::unlink(path.c_str()) != 0) {
        std::cerr << "[flightrec] WARNING: snapshot limit could not delete " << path << ": "
                  << std::strerror(errno) << "\n";
        continue;
      }
      --count;
      total -= s.bytes;
      snapshots_deleted_.fetch_add(1, std::memory_order_relaxed);
      std::cout << "[flightrec] Snapshot limit: deleted " << path << " (" << s.bytes << " bytes)\n";
      if (log_cb_) log_cb_("Snapshot limit: deleted " + s.name);
    }
  }

  uint64_t snapshots_deleted() const { return snapshots_deleted_.load(std::memory_order_relaxed); }

  void fill_stats(flightrec_stats_t& out) const {
    std::memset(&out, 0, sizeof(out));
    out.messages_ingested = messages_ingested_.load(std::memory_order_relaxed);
    out.messages_written = messages_written_.load(std::memory_order_relaxed);
    out.bytes_written = bytes_written_.load(std::memory_order_relaxed);
    out.ring_drops = queue_.drops();
    out.fault_events = fault_events_.load(std::memory_order_relaxed);
    out.snapshots_sealed = snapshots_sealed_.load(std::memory_order_relaxed);
    out.qnx_cycles_per_sec = cycles_per_sec_;
    {
      std::lock_guard<std::mutex> lock(lat_mu_);
      out.ipc_ingest_max_ns = lat_max_ns_;
      if (lat_count_ > 0) {
        std::vector<uint64_t> tmp(lat_samples_, lat_samples_ + lat_count_);
        std::sort(tmp.begin(), tmp.end());
        out.ipc_ingest_p50_ns = tmp[tmp.size() / 2];
        out.ipc_ingest_p99_ns = tmp[(tmp.size() * 99) / 100];
      }
    }
    {
      std::lock_guard<std::mutex> lock(path_mu_);
      std::strncpy(out.active_mcap_path, active_path_.c_str(),
                   sizeof(out.active_mcap_path) - 1);
      std::strncpy(out.last_snapshot_path, last_snapshot_path_.c_str(),
                   sizeof(out.last_snapshot_path) - 1);
    }
  }

  std::string format_status_json(uint64_t active_clients,
                                 uint64_t crashed_clients,
                                 uint64_t throttled_messages) const {
    flightrec_stats_t s {};
    fill_stats(s);
    std::ostringstream oss;
    oss << "{"
        << "\"device\":\"/dev/flightrec\","
#if defined(__QNX__) || defined(__QNXNTO__)
        << "\"os\":\"QNX 8.0\","
#else
        << "\"os\":\"Linux-host\","
#endif
        << "\"compression\":\"" << json_escape(cfg_.compression) << "\","
        << "\"messages_ingested\":" << s.messages_ingested << ","
        << "\"messages_written\":" << s.messages_written << ","
        << "\"bytes_written\":" << s.bytes_written << ","
        << "\"ring_drops\":" << s.ring_drops << ","
        << "\"throttled_messages\":" << throttled_messages << ","
        << "\"active_clients\":" << active_clients << ","
        << "\"crashed_clients\":" << crashed_clients << ","
        << "\"fault_events\":" << s.fault_events << ","
        << "\"snapshots_sealed\":" << s.snapshots_sealed << ","
        << "\"snapshots_deleted\":" << snapshots_deleted() << ","
        << "\"ipc_ingest_p50_ns\":" << s.ipc_ingest_p50_ns << ","
        << "\"ipc_ingest_p99_ns\":" << s.ipc_ingest_p99_ns << ","
        << "\"ipc_ingest_max_ns\":" << s.ipc_ingest_max_ns << ","
        << "\"active_mcap_path\":\"" << json_escape(s.active_mcap_path) << "\","
        << "\"last_snapshot_path\":\"" << json_escape(s.last_snapshot_path) << "\","
        << "\"recording_error\":\"" << json_escape(recording_error()) << "\""
        << "}\n";
    return oss.str();
  }

  // Empty while the live recording is intact, else why it stopped being written.
  std::string recording_error() const {
    std::lock_guard<std::mutex> lock(writer_mu_);
    const int err = durable_writer_.error();
    return err == 0 ? std::string() : std::string(std::strerror(err));
  }

 private:
  mcap::McapWriterOptions make_writer_options() const {
    mcap::McapWriterOptions opts("qnx-flightrec");
    opts.compression = resolve_compression(cfg_.compression);
    opts.chunkSize = 64 * 1024;
    opts.enableDataCRC = true;
    opts.noSummaryCRC = false;
    opts.library = "qnx-mcap/1.0 (QNX OS 8.0)";
    return opts;
  }

  void configure_writer_priority() {
#if defined(__QNX__) || defined(__QNXNTO__)
    // Lower priority than the /dev/flightrec IPC receiver threads so disk writes
    // never preempt real-time telemetry ingestion.
    struct sched_param sp {};
    sp.sched_priority = cfg_.writer_rt_priority;
    (void)pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
#endif
  }

  void writer_loop() {
    configure_writer_priority();
    while (running_.load(std::memory_order_acquire)) {
      bool worked = drain_once();
      flush_if_due();
      process_pending_snapshots();
      if (!worked) {
        std::unique_lock<std::mutex> lock(cv_mu_);
        cv_.wait_for(lock, std::chrono::milliseconds(20));
      }
    }
  }

  bool drain_once() {
    std::lock_guard<std::mutex> dlock(drain_mu_);
    bool did_work = false;
    RecordSlot slot {};
    while (queue_.pop(slot)) {
      did_work = true;
      history_.record(slot);
      {
        std::lock_guard<std::mutex> wlock(writer_mu_);
        mcap::Message msg;
        msg.channelId = slot.channel_id;
        msg.sequence = slot.sequence;
        msg.logTime = slot.log_time_ns;
        msg.publishTime = slot.publish_time_ns;
        msg.data = reinterpret_cast<const std::byte*>(slot.payload);
        msg.dataSize = slot.payload_len;
        auto st = writer_.write(msg);
        if (st.ok() && durable_writer_.error() == 0) {
          messages_written_.fetch_add(1, std::memory_order_relaxed);
          bytes_written_.store(durable_writer_.size(), std::memory_order_relaxed);
        }
        if (!unflushed_since_) unflushed_since_ = arrival_time(slot.log_time_ns);
      }
      broadcast_message_live(slot);
    }
    return did_work;
  }

  // When a message reached the recorder, on the steady clock. It may have waited in the
  // ring while the last flush's fsync() blocked this thread; counting its age from now
  // would add that wait to flush_ms on a slow disk. The wall clock can be stepped, so
  // the age is kept within 0..flush_ms.
  std::chrono::steady_clock::time_point arrival_time(uint64_t log_time_ns) const {
    const uint64_t now_ns = wall_now_ns();
    const std::chrono::nanoseconds age(now_ns > log_time_ns ? now_ns - log_time_ns : 0);
    const std::chrono::nanoseconds limit = std::chrono::milliseconds(cfg_.flush_ms);
    return std::chrono::steady_clock::now() -
           std::chrono::duration_cast<std::chrono::steady_clock::duration>(std::min(age, limit));
  }

  // Writes the open chunk once its oldest message is flush_ms old (see SinkConfig).
  void flush_if_due() {
    if (cfg_.flush_ms == 0) return;
    std::lock_guard<std::mutex> wlock(writer_mu_);
    if (!unflushed_since_ ||
        std::chrono::steady_clock::now() - *unflushed_since_ <
            std::chrono::milliseconds(cfg_.flush_ms)) {
      return;
    }
    writer_.closeLastChunk();  // write() + fsync() through DurableFileWriter::flush()
    bytes_written_.store(durable_writer_.size(), std::memory_order_relaxed);
    unflushed_since_.reset();
  }

  // ---- Lightweight non-blocking TCP mirror for host foxglove_bridge.py ----
  // Recording goes on without it, but say so: otherwise the bridge just shows no
  // data, and nothing tells anyone the port was taken.
  void start_live_tcp_server() {
    const auto give_up = [this](int fd, const char* op) {
      const int err = errno;
      if (fd >= 0) ::close(fd);
      std::cerr << "[flightrec] WARNING: Live mirror NOT running: tcp port " << cfg_.live_tcp_port
                << ": " << op << ": " << std::strerror(err)
                << " (recording continues; the bridge will show no live data)\n";
    };
    int fd = ::socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return give_up(fd, "socket");
    int opt = 1;
    ::setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    struct sockaddr_in addr {};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons(cfg_.live_tcp_port);
    if (::bind(fd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) < 0) {
      return give_up(fd, "bind");
    }
    if (::listen(fd, 4) < 0) return give_up(fd, "listen");
    listen_fd_.store(fd, std::memory_order_release);
    live_running_.store(true, std::memory_order_release);
    accept_thread_ = std::thread([this]() { accept_loop(); });
    std::cout << "[flightrec] Live Foxglove mirror listening on tcp://0.0.0.0:"
              << cfg_.live_tcp_port << "\n";
  }

  void stop_live_tcp_server() {
    live_running_.store(false, std::memory_order_release);
    if (accept_thread_.joinable()) {
      accept_thread_.join();
    }
    int fd = listen_fd_.exchange(-1, std::memory_order_acq_rel);
    if (fd >= 0) {
      ::close(fd);
    }
    std::lock_guard<std::mutex> lock(live_mu_);
    for (int cfd : live_clients_) {
      ::close(cfd);
    }
    live_clients_.clear();
  }

  void accept_loop() {
    while (live_running_.load(std::memory_order_acquire)) {
      int lfd = listen_fd_.load(std::memory_order_acquire);
      if (lfd < 0) break;
      struct pollfd pfd { lfd, POLLIN, 0 };
      int prc = ::poll(&pfd, 1, 200);
      if (prc <= 0) continue;
      int cfd = ::accept(lfd, nullptr, nullptr);
      if (cfd < 0) continue;

      // Replay existing schemas and channels immediately to newly connected bridge
      std::vector<RegisteredSchema> s_snap;
      std::vector<RegisteredChannel> c_snap;
      {
        std::lock_guard<std::mutex> rlock(registry_mu_);
        for (const auto& kv : schemas_) s_snap.push_back(kv.second);
        for (const auto& kv : channels_) c_snap.push_back(kv.second);
      }
      {
        std::lock_guard<std::mutex> lock(live_mu_);
        bool ok = true;
        for (const auto& s : s_snap) ok = ok && send_line_fd(cfd, format_schema_line(s));
        for (const auto& c : c_snap) ok = ok && send_line_fd(cfd, format_channel_line(c));
        if (ok) {
          live_clients_.push_back(cfd);
        } else {
          ::close(cfd);
        }
      }
    }
  }

  static std::string format_schema_line(const RegisteredSchema& s) {
    std::ostringstream oss;
    oss << "{\"type\":\"schema\",\"id\":" << s.id
        << ",\"name\":\"" << json_escape(s.name)
        << "\",\"encoding\":\"" << json_escape(s.encoding)
        << "\",\"data\":\"" << json_escape(s.data) << "\"}\n";
    return oss.str();
  }

  static std::string format_channel_line(const RegisteredChannel& c) {
    std::ostringstream oss;
    oss << "{\"type\":\"channel\",\"id\":" << c.id
        << ",\"schema_id\":" << c.schema_id
        << ",\"topic\":\"" << json_escape(c.topic)
        << "\",\"encoding\":\"" << json_escape(c.encoding) << "\"}\n";
    return oss.str();
  }

  void broadcast_schema_live(const RegisteredSchema& s) {
    broadcast_line(format_schema_line(s));
  }

  void broadcast_channel_live(const RegisteredChannel& c) {
    broadcast_line(format_channel_line(c));
  }

  void broadcast_message_live(const RecordSlot& slot) {
    std::string payload_str(reinterpret_cast<const char*>(slot.payload),
                            slot.payload_len);
    const bool looks_json = !payload_str.empty() &&
                            (payload_str.front() == '{' || payload_str.front() == '[');
    if (looks_json) {
      // The mirror is one JSON object per line. Valid JSON only has raw newlines as
      // whitespace, so this keeps it equal while stopping a client's payload from
      // starting a forged "schema"/"channel" line of its own.
      std::replace(payload_str.begin(), payload_str.end(), '\n', ' ');
      std::replace(payload_str.begin(), payload_str.end(), '\r', ' ');
    }
    std::ostringstream oss;
    oss << "{\"type\":\"message\",\"channel_id\":" << slot.channel_id
        << ",\"seq\":" << slot.sequence
        << ",\"log_time_ns\":" << slot.log_time_ns
        << ",\"payload\":";
    if (looks_json) {
      oss << payload_str;
    } else {
      oss << "\"" << json_escape(payload_str) << "\"";
    }
    oss << "}\n";
    broadcast_line(oss.str());
  }

  static bool send_line_fd(int fd, const std::string& line) {
    const char* p = line.data();
    size_t rem = line.size();
    while (rem > 0) {
      // Non-blocking send: drop stalled host bridge clients rather than blocking RT IPC/writer
      ssize_t n = ::send(fd, p, rem, MSG_DONTWAIT | MSG_NOSIGNAL);
      if (n <= 0) return false;
      p += n;
      rem -= static_cast<size_t>(n);
    }
    return true;
  }

  void broadcast_line(const std::string& line) {
    std::lock_guard<std::mutex> lock(live_mu_);
    if (live_clients_.empty()) return;
    live_clients_.erase(
        std::remove_if(live_clients_.begin(), live_clients_.end(),
                       [&](int cfd) {
                         if (!send_line_fd(cfd, line)) {
                           ::close(cfd);
                           return true;
                         }
                         return false;
                       }),
        live_clients_.end());
  }

  SinkConfig cfg_;
  PreallocatedRingQueue queue_;
  RollingHistoryBuffer history_;

  mutable std::mutex drain_mu_;
  mutable std::mutex writer_mu_;
  DurableFileWriter durable_writer_;
  mcap::McapWriter writer_;

  struct PendingSnapshot {
    std::string reason;
    uint64_t due_ms = 0;
    uint32_t triggers = 1;
  };
  static constexpr size_t kMaxPendingSnapshots = 64;
  std::mutex snap_req_mu_;
  std::deque<PendingSnapshot> pending_snapshots_;

  static constexpr size_t kLatWindow = 1024;
  mutable std::mutex lat_mu_;
  uint64_t lat_samples_[kLatWindow] = {};
  size_t lat_idx_ = 0;
  size_t lat_count_ = 0;
  uint64_t lat_max_ns_ = 0;

  mutable std::mutex registry_mu_;
  uint16_t next_schema_id_ = 1;
  uint16_t next_channel_id_ = 1;
  std::unordered_map<uint16_t, RegisteredSchema> schemas_;
  std::unordered_map<uint16_t, RegisteredChannel> channels_;

  mutable std::mutex path_mu_;
  std::string active_path_;
  std::string last_snapshot_path_;

  std::atomic<bool> running_{false};
  std::mutex cv_mu_;
  std::condition_variable cv_;
  std::thread writer_thread_;
  // When the first message not yet on disk reached the recorder (writer_mu_).
  std::optional<std::chrono::steady_clock::time_point> unflushed_since_;

  std::atomic<uint64_t> messages_ingested_{0};
  std::atomic<uint64_t> messages_written_{0};
  std::atomic<uint64_t> bytes_written_{0};
  std::atomic<uint64_t> fault_events_{0};
  std::atomic<uint64_t> snapshots_sealed_{0};
  std::atomic<uint64_t> next_snapshot_seq_{0};
  std::atomic<uint64_t> snapshots_deleted_{0};
  std::mutex retention_mu_;
  std::function<void(const std::string&)> log_cb_;
  uint64_t cycles_per_sec_ = 1000000000ULL;

  std::atomic<int> listen_fd_{-1};
  std::atomic<bool> live_running_{false};
  std::thread accept_thread_;
  std::mutex live_mu_;
  std::vector<int> live_clients_;
};

std::string McapSink::compression_problem(const std::string& name) {
  if (name == "none") return "";
  if (name == "lz4") return lz4_built_in() ? "" : "this build has no LZ4 support (built with MCAP_COMPRESSION_NO_LZ4)";
  if (name == "zstd") return zstd_built_in() ? "" : "this build has no Zstd support (built with MCAP_COMPRESSION_NO_ZSTD)";
  return "unknown compression '" + name + "' (use none, lz4 or zstd)";
}

McapSink::McapSink(const SinkConfig& cfg) : impl_(std::make_unique<Impl>(cfg)) {}
McapSink::~McapSink() { stop(); }

bool McapSink::start() {
  // Set before the writer thread starts; emit_log reads log_channel_id_ when it runs.
  impl_->set_log_callback([this](const std::string& msg) { emit_log(3, "flightrec", msg); });
  if (!impl_->start()) {
    return false;
  }
  uint16_t fault_schema = register_schema(
      schemas::kFaultEventName, "jsonschema", schemas::kFaultEventJson);
  fault_channel_id_ = register_channel("/flightrec/faults", "json", fault_schema);

  uint16_t log_schema = register_schema(
      schemas::kFoxgloveLogName, "jsonschema", schemas::kFoxgloveLogJson);
  log_channel_id_ = register_channel("/flightrec/logs", "json", log_schema);
  return true;
}

void McapSink::stop() { impl_->stop(); }

uint16_t McapSink::register_schema(const std::string& name,
                                   const std::string& encoding,
                                   const std::string& data) {
  return impl_->register_schema(name, encoding, data);
}

uint16_t McapSink::register_channel(const std::string& topic,
                                    const std::string& encoding,
                                    uint16_t schema_id) {
  return impl_->register_channel(topic, encoding, schema_id);
}

bool McapSink::has_channel(uint16_t channel_id) const {
  return impl_->has_channel(channel_id);
}

bool McapSink::enqueue_message(uint16_t channel_id,
                               uint32_t sequence,
                               uint64_t log_time_ns,
                               uint64_t publish_time_ns,
                               const void* data,
                               uint32_t len) {
  return impl_->enqueue_message(channel_id, sequence, log_time_ns,
                                publish_time_ns, data, len);
}

void McapSink::record_ipc_latency_ns(uint64_t duration_ns) {
  impl_->record_ipc_latency_ns(duration_ns);
}

void McapSink::emit_fault_event(flightrec_fault_kind_t kind,
                                uint32_t severity,
                                const std::string& source,
                                int32_t pid,
                                const std::string& reason,
                                const std::string& snapshot_path) {
  impl_->increment_fault_count();
  const uint64_t ts = wall_now_ns();
  std::ostringstream oss;
  oss << "{"
      << "\"timestamp_ns\":" << ts << ","
      << "\"fault_kind\":\"" << fault_kind_str(kind) << "\","
      << "\"severity\":" << severity << ","
      << "\"source\":\"" << json_escape(source) << "\","
      << "\"pid\":" << pid << ","
      << "\"reason\":\"" << json_escape(reason) << "\","
      << "\"snapshot_path\":\"" << json_escape(snapshot_path) << "\""
      << "}";
  static std::atomic<uint32_t> fault_seq{0};
  const std::string payload = oss.str();
  enqueue_message(fault_channel_id_, fault_seq.fetch_add(1), ts, ts,
                  payload.data(), static_cast<uint32_t>(payload.size()));
  emit_log(severity >= 3 ? 4 : 3, source,
           std::string("[") + fault_kind_str(kind) + "] " + reason);
}

void McapSink::emit_log(uint32_t level,
                        const std::string& source,
                        const std::string& message) {
  const uint64_t ts = wall_now_ns();
  std::ostringstream oss;
  oss << "{"
      << "\"timestamp\":{\"sec\":" << (ts / 1000000000ULL)
      << ",\"nsec\":" << (ts % 1000000000ULL) << "},"
      << "\"level\":" << level << ","
      << "\"message\":\"" << json_escape(message) << "\","
      << "\"name\":\"" << json_escape(source) << "\","
      << "\"file\":\"flightrec\","
      << "\"line\":0"
      << "}";
  static std::atomic<uint32_t> log_seq{0};
  const std::string payload = oss.str();
  enqueue_message(log_channel_id_, log_seq.fetch_add(1), ts, ts,
                  payload.data(), static_cast<uint32_t>(payload.size()));
}

std::string McapSink::seal_snapshot(const std::string& reason) {
  return impl_->seal_snapshot(reason);
}

void McapSink::request_async_snapshot(const std::string& reason) {
  impl_->request_async_snapshot(reason);
}

void McapSink::fill_stats(flightrec_stats_t& out) const {
  impl_->fill_stats(out);
}

std::string McapSink::format_status_json(uint64_t active_clients,
                                         uint64_t crashed_clients,
                                         uint64_t throttled_messages) const {
  return impl_->format_status_json(active_clients, crashed_clients, throttled_messages);
}

}  // namespace flightrec
