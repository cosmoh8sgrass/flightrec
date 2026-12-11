#pragma once

#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include <fcntl.h>
#include <sys/uio.h>
#include <unistd.h>

#if defined(__QNX__) || defined(__QNXNTO__)
#include <devctl.h>
#include <sys/neutrino.h>
#else
#include <sys/socket.h>
#include <sys/un.h>
#endif

#include "flightrec/protocol.h"

namespace flightrec {

inline uint64_t realtime_now_ns() {
  using namespace std::chrono;
  return static_cast<uint64_t>(
      duration_cast<nanoseconds>(system_clock::now().time_since_epoch())
          .count());
}

// Lightweight client SDK for publishing telemetry into /dev/flightrec.
// - On QNX 8.0: uses native open("/dev/flightrec"), devctl(), and write()
//   (backed by Neutrino MsgSend / _IO_DEVCTL / _IO_WRITE).
// - On Linux host verification builds: uses a UNIX-domain socket with identical
//   protocol framing & kernel-detected disconnect semantics.
class Client {
 public:
  Client() = default;
  ~Client() { disconnect(false); }

  Client(const Client&) = delete;
  Client& operator=(const Client&) = delete;

  bool connect(const std::string& device_path = "") {
    if (fd_ >= 0) {
      return true;
    }
    link_lost_ = false;
#if defined(__QNX__) || defined(__QNXNTO__)
    const std::string path =
        device_path.empty() ? FLIGHTREC_DEVICE_PATH : device_path;
    fd_ = ::open(path.c_str(), O_RDWR);
    return fd_ >= 0;
#else
    const std::string path =
        device_path.empty() ? FLIGHTREC_POSIX_SOCK_PATH : device_path;
    struct sockaddr_un addr {};
    if (path.size() >= sizeof(addr.sun_path)) {
      errno = ENAMETOOLONG;  // a truncated path would reach some other socket
      return false;
    }
    fd_ = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd_ < 0) {
      return false;
    }
    addr.sun_family = AF_UNIX;
    std::strncpy(addr.sun_path, path.c_str(), sizeof(addr.sun_path) - 1);
    if (::connect(fd_, reinterpret_cast<struct sockaddr*>(&addr),
                  sizeof(addr)) < 0) {
      ::close(fd_);
      fd_ = -1;
      return false;
    }
    return true;
#endif
  }

  // If graceful == true, sends DCMD_FLIGHTREC_UNREGISTER_CLIENT before closing
  // so /dev/flightrec knows this was a normal shutdown (not a crash).
  void disconnect(bool graceful = true) {
    if (fd_ < 0) {
      return;
    }
    if (graceful && registered_) {
      (void)send_devctl(DCMD_FLIGHTREC_UNREGISTER_CLIENT, nullptr, 0);
    }
    ::close(fd_);
    fd_ = -1;
    registered_ = false;
  }

  bool is_connected() const { return fd_ >= 0; }

  // True once the connection itself broke (the daemon died or restarted), as opposed
  // to the daemon refusing one request. A lost connection never recovers: disconnect(false),
  // then connect() and register again.
  bool link_lost() const { return link_lost_; }

  bool register_client(const std::string& name,
                       flightrec_criticality_t criticality,
                       uint32_t heartbeat_timeout_ms = 0,
                       uint32_t* out_id = nullptr) {
    flightrec_reg_client_t req {};
    std::strncpy(req.client_name, name.c_str(), sizeof(req.client_name) - 1);
    req.criticality = static_cast<uint32_t>(criticality);
    req.heartbeat_timeout_ms = heartbeat_timeout_ms;
    req.client_pid = static_cast<int32_t>(::getpid());
    if (!send_devctl(DCMD_FLIGHTREC_REGISTER_CLIENT, &req, sizeof(req))) {
      return false;
    }
    registered_ = true;
    client_id_ = req.client_id_out;
    if (out_id) {
      *out_id = client_id_;
    }
    return true;
  }

  uint16_t register_schema(const std::string& name,
                           const std::string& encoding,
                           const std::string& schema_data) {
    if (schema_data.size() >= FLIGHTREC_MAX_SCHEMA_LEN) {
      return 0;
    }
    flightrec_reg_schema_t req {};
    std::strncpy(req.name, name.c_str(), sizeof(req.name) - 1);
    std::strncpy(req.encoding, encoding.c_str(), sizeof(req.encoding) - 1);
    req.data_len = static_cast<uint32_t>(schema_data.size());
    std::memcpy(req.data, schema_data.data(), schema_data.size());
    if (!send_devctl(DCMD_FLIGHTREC_REGISTER_SCHEMA, &req, sizeof(req))) {
      return 0;
    }
    return req.schema_id_out;
  }

  uint16_t register_channel(const std::string& topic,
                            const std::string& encoding,
                            uint16_t schema_id) {
    flightrec_reg_channel_t req {};
    std::strncpy(req.topic, topic.c_str(), sizeof(req.topic) - 1);
    std::strncpy(req.encoding, encoding.c_str(), sizeof(req.encoding) - 1);
    req.schema_id = schema_id;
    if (!send_devctl(DCMD_FLIGHTREC_REGISTER_CHANNEL, &req, sizeof(req))) {
      return 0;
    }
    return req.channel_id_out;
  }

  bool publish(uint16_t channel_id,
               uint32_t sequence,
               const void* data,
               size_t len,
               uint64_t publish_time_ns = 0) {
    if (fd_ < 0 || len > FLIGHTREC_MAX_PAYLOAD_LEN) {
      return false;
    }
    flightrec_msg_hdr_t hdr {};
    hdr.magic = FLIGHTREC_MSG_MAGIC;
    hdr.version = FLIGHTREC_WIRE_VERSION;
    hdr.channel_id = channel_id;
    hdr.sequence = sequence;
    hdr.payload_len = static_cast<uint32_t>(len);
    hdr.publish_time_ns = publish_time_ns ? publish_time_ns : realtime_now_ns();
    if (len > 0 && data == nullptr) {
      return false;
    }
    const size_t total = sizeof(hdr) + len;

    // No heap allocation on this path: it runs inside the ASan error-report
    // callback (see sanitizer_report.hpp), where the allocator must not be re-entered.
#if defined(__QNX__) || defined(__QNXNTO__)
    struct iovec iov[2];
    iov[0].iov_base = &hdr;
    iov[0].iov_len = sizeof(hdr);
    iov[1].iov_base = const_cast<void*>(data);
    iov[1].iov_len = len;
    ssize_t wr = ::writev(fd_, iov, len > 0 ? 2 : 1);
    if (wr < 0) note_qnx_error(errno);
    return wr == static_cast<ssize_t>(total);
#else
    flightrec_posix_frame_t frame {};
    frame.magic = FLIGHTREC_MSG_MAGIC;
    frame.op = FLIGHTREC_POSIX_OP_WRITE;
    frame.cmd = 0;
    frame.payload_len = static_cast<uint32_t>(total);
    if (!write_all(&frame, sizeof(frame)) ||
        !write_all(&hdr, sizeof(hdr)) ||
        (len > 0 && !write_all(data, len))) {
      return false;
    }
    flightrec_posix_reply_t rep {};
    if (!read_all(&rep, sizeof(rep))) {
      return false;
    }
    return rep.status == 0;
#endif
  }

  bool publish_json(uint16_t channel_id,
                    uint32_t sequence,
                    const std::string& json_str,
                    uint64_t publish_time_ns = 0) {
    return publish(channel_id, sequence, json_str.data(), json_str.size(),
                   publish_time_ns);
  }

  bool heartbeat() {
    return send_devctl(DCMD_FLIGHTREC_HEARTBEAT, nullptr, 0);
  }

  bool inject_fault(flightrec_fault_kind_t kind,
                    uint32_t severity,
                    const std::string& source,
                    const std::string& reason,
                    bool seal_snapshot = true,
                    int32_t offending_pid = 0) {
    return inject_fault(kind, severity, source.c_str(), reason.c_str(),
                        seal_snapshot, offending_pid);
  }

  // const char* overload never allocates, so it is safe from a sanitizer callback.
  bool inject_fault(flightrec_fault_kind_t kind,
                    uint32_t severity,
                    const char* source,
                    const char* reason,
                    bool seal_snapshot = true,
                    int32_t offending_pid = 0) {
    flightrec_fault_req_t req {};
    req.fault_kind = static_cast<uint32_t>(kind);
    req.severity = severity;
    req.offending_pid = offending_pid ? offending_pid : static_cast<int32_t>(::getpid());
    req.seal_snapshot = seal_snapshot ? 1u : 0u;
    std::strncpy(req.source, source, sizeof(req.source) - 1);
    std::strncpy(req.reason, reason, sizeof(req.reason) - 1);
    return send_devctl(DCMD_FLIGHTREC_INJECT_FAULT, &req, sizeof(req));
  }

  bool seal_snapshot(const std::string& reason, std::string* snapshot_path_out) {
    flightrec_seal_req_t req {};
    std::strncpy(req.reason, reason.c_str(), sizeof(req.reason) - 1);
    if (!send_devctl(DCMD_FLIGHTREC_SEAL_SNAPSHOT, &req, sizeof(req))) {
      return false;
    }
    if (snapshot_path_out) {
      *snapshot_path_out = std::string(req.snapshot_path_out);
    }
    return true;
  }

  bool get_stats(flightrec_stats_t& stats_out) {
    std::memset(&stats_out, 0, sizeof(stats_out));
    return send_devctl(DCMD_FLIGHTREC_GET_STATS, &stats_out, sizeof(stats_out));
  }

  // The JSON that `cat /dev/flightrec` prints. It carries what the fixed-size
  // stats struct cannot, such as why the live recording stopped being written.
  bool read_status_json(std::string& json_out) {
    json_out.clear();
    if (fd_ < 0) {
      return false;
    }
#if defined(__QNX__) || defined(__QNXNTO__)
    // The resource manager builds a fresh status each time a read starts at offset 0.
    if (::lseek(fd_, 0, SEEK_SET) < 0) {
      return false;
    }
    char buf[1024];
    for (;;) {
      ssize_t n = ::read(fd_, buf, sizeof(buf));
      if (n < 0) {
        if (errno == EINTR) continue;
        note_qnx_error(errno);
        return false;
      }
      if (n == 0) break;
      json_out.append(buf, static_cast<size_t>(n));
    }
    return true;
#else
    flightrec_posix_frame_t frame {};
    frame.magic = FLIGHTREC_MSG_MAGIC;
    frame.op = FLIGHTREC_POSIX_OP_READ;
    if (!write_all(&frame, sizeof(frame))) {
      return false;
    }
    flightrec_posix_reply_t rep {};
    if (!read_all(&rep, sizeof(rep))) {
      return false;
    }
    json_out.resize(rep.payload_len);
    if (rep.payload_len > 0 && !read_all(&json_out[0], rep.payload_len)) {
      json_out.clear();
      return false;
    }
    return rep.status == 0;
#endif
  }

 private:
  bool send_devctl(uint32_t cmd, void* data, size_t len) {
    if (fd_ < 0) {
      return false;
    }
#if defined(__QNX__) || defined(__QNXNTO__)
    int rc = ::devctl(fd_, static_cast<int>(cmd), data, len, nullptr);
    note_qnx_error(rc);  // devctl() returns the error number instead of setting errno
    return rc == EOK;
#else
    flightrec_posix_frame_t frame {};
    frame.magic = FLIGHTREC_MSG_MAGIC;
    frame.op = FLIGHTREC_POSIX_OP_DEVCTL;
    frame.cmd = cmd;
    frame.payload_len = static_cast<uint32_t>(len);
    if (!write_all(&frame, sizeof(frame))) {
      return false;
    }
    if (len > 0 && data != nullptr && !write_all(data, len)) {
      return false;
    }
    flightrec_posix_reply_t rep {};
    if (!read_all(&rep, sizeof(rep))) {
      return false;
    }
    if (rep.payload_len > 0) {
      if (data != nullptr && rep.payload_len <= len) {
        if (!read_all(data, rep.payload_len)) {
          return false;
        }
      } else {
        std::vector<uint8_t> discard(rep.payload_len);
        if (!read_all(discard.data(), discard.size())) {
          return false;
        }
      }
    }
    return rep.status == 0;
#endif
  }

#if defined(__QNX__) || defined(__QNXNTO__)
  // MsgSend() reports a server that died with ESRCH, and a connection whose
  // channel is gone with EBADF; any other error is one refused request.
  void note_qnx_error(int err) {
    if (err == ESRCH || err == EBADF) link_lost_ = true;
  }
#else
  // A short read or write leaves the stream out of step, so the link is lost
  // even if the daemon is still running.
  bool write_all(const void* buf, size_t len) {
    const auto* p = static_cast<const uint8_t*>(buf);
    size_t sent = 0;
    while (sent < len) {
      ssize_t n = ::send(fd_, p + sent, len - sent, MSG_NOSIGNAL);
      if (n <= 0) {
        if (n < 0 && errno == EINTR) continue;
        link_lost_ = true;
        return false;
      }
      sent += static_cast<size_t>(n);
    }
    return true;
  }

  bool read_all(void* buf, size_t len) {
    auto* p = static_cast<uint8_t*>(buf);
    size_t got = 0;
    while (got < len) {
      ssize_t n = ::recv(fd_, p + got, len - got, 0);
      if (n <= 0) {
        if (n < 0 && errno == EINTR) continue;
        link_lost_ = true;
        return false;
      }
      got += static_cast<size_t>(n);
    }
    return true;
  }
#endif

  int fd_ = -1;
  bool registered_ = false;
  bool link_lost_ = false;
  uint32_t client_id_ = 0;
};

}  // namespace flightrec
