// POSIX UNIX-domain socket transport backend for Linux host TDD & CI builds.
// Mirrors the exact QNX 8.0 /dev/flightrec protocol and crash-disconnect semantics
// (EOF without DCMD_FLIGHTREC_UNREGISTER_CLIENT -> FAULT_KERNEL_DISCONNECT).

#if !defined(__QNX__) && !defined(__QNXNTO__)

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <iostream>
#include <memory>
#include <string>
#include <thread>
#include <vector>

#include <poll.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include "flightrec/protocol.h"
#include "flightrec_engine.hpp"

namespace flightrec {
namespace {

uint64_t wall_now_ns() {
  using namespace std::chrono;
  return static_cast<uint64_t>(
      duration_cast<nanoseconds>(system_clock::now().time_since_epoch())
          .count());
}

bool read_exact(int fd, void* buf, size_t len) {
  auto* p = static_cast<uint8_t*>(buf);
  size_t got = 0;
  while (got < len) {
    ssize_t n = ::recv(fd, p + got, len - got, 0);
    if (n <= 0) {
      if (n < 0 && errno == EINTR) continue;
      return false;
    }
    got += static_cast<size_t>(n);
  }
  return true;
}

bool send_reply(int fd, int32_t status, const void* data, uint32_t len) {
  flightrec_posix_reply_t rep{status, len};
  if (::send(fd, &rep, sizeof(rep), MSG_NOSIGNAL) != static_cast<ssize_t>(sizeof(rep))) {
    return false;
  }
  if (len > 0 && data != nullptr) {
    const auto* p = static_cast<const uint8_t*>(data);
    uint32_t sent = 0;
    while (sent < len) {
      ssize_t n = ::send(fd, p + sent, len - sent, MSG_NOSIGNAL);
      if (n <= 0) {
        if (n < 0 && errno == EINTR) continue;
        return false;
      }
      sent += static_cast<uint32_t>(n);
    }
  }
  return true;
}

void handle_client_session(int cfd, FlightRecEngine& engine, std::atomic<bool>& stop_flag) {
  int32_t peer_pid = 0;
#if defined(SO_PEERCRED)
  struct ucred cred {};
  socklen_t cred_len = sizeof(cred);
  if (::getsockopt(cfd, SOL_SOCKET, SO_PEERCRED, &cred, &cred_len) == 0) {
    peer_pid = static_cast<int32_t>(cred.pid);
  }
#endif

  uint32_t client_id = 0;
  std::vector<uint8_t> payload_buf;
  bool recorder_stopping = false;

  for (;;) {
    if (stop_flag.load(std::memory_order_acquire)) {
      recorder_stopping = true;
      break;
    }
    struct pollfd pfd { cfd, POLLIN, 0 };
    int prc = ::poll(&pfd, 1, 100);
    if (prc == 0) continue;
    if (prc < 0) {
      if (errno == EINTR) continue;
      break;
    }

    flightrec_posix_frame_t frame {};
    if (!read_exact(cfd, &frame, sizeof(frame))) {
      break;  // Client closed socket or crashed (EOF/RST)
    }
    if (frame.magic != FLIGHTREC_MSG_MAGIC ||
        frame.payload_len > sizeof(flightrec_msg_hdr_t) + FLIGHTREC_MAX_PAYLOAD_LEN + 4096u) {
      send_reply(cfd, EINVAL, nullptr, 0);
      break;
    }

    payload_buf.resize(frame.payload_len);
    if (frame.payload_len > 0 &&
        !read_exact(cfd, payload_buf.data(), frame.payload_len)) {
      break;
    }

    if (frame.op == FLIGHTREC_POSIX_OP_WRITE) {
      const auto t0 = std::chrono::steady_clock::now();
      if (payload_buf.size() < sizeof(flightrec_msg_hdr_t)) {
        send_reply(cfd, EINVAL, nullptr, 0);
        continue;
      }
      flightrec_msg_hdr_t hdr {};
      std::memcpy(&hdr, payload_buf.data(), sizeof(hdr));
      if (hdr.magic != FLIGHTREC_MSG_MAGIC ||
          sizeof(hdr) + hdr.payload_len != payload_buf.size()) {
        send_reply(cfd, EINVAL, nullptr, 0);
        continue;
      }
      const int rc = engine.ingest_message(client_id, hdr,
                                           payload_buf.data() + sizeof(hdr),
                                           wall_now_ns());
      const uint64_t dur_ns = static_cast<uint64_t>(
          std::chrono::duration_cast<std::chrono::nanoseconds>(
              std::chrono::steady_clock::now() - t0)
              .count());
      engine.record_ipc_latency_ns(dur_ns > 0 ? dur_ns : 1);
      send_reply(cfd, rc, nullptr, 0);
    } else if (frame.op == FLIGHTREC_POSIX_OP_READ) {
      std::string json = engine.status_json();
      send_reply(cfd, 0, json.data(), static_cast<uint32_t>(json.size()));
    } else if (frame.op == FLIGHTREC_POSIX_OP_DEVCTL) {
      switch (frame.cmd) {
        case DCMD_FLIGHTREC_REGISTER_CLIENT: {
          // As on QNX (resmgr_qnx.cpp): a second registration would orphan the first
          // record, whose heartbeat deadline would then fire a false watchdog fault.
          if (client_id != 0) {
            send_reply(cfd, EALREADY, nullptr, 0);
            break;
          }
          if (payload_buf.size() < sizeof(flightrec_reg_client_t)) {
            send_reply(cfd, EINVAL, nullptr, 0);
            break;
          }
          flightrec_reg_client_t req {};
          std::memcpy(&req, payload_buf.data(), sizeof(req));
          client_id = engine.register_client(req, peer_pid);
          req.client_id_out = client_id;
          if (peer_pid > 0) req.client_pid = peer_pid;
          send_reply(cfd, 0, &req, sizeof(req));
          break;
        }
        case DCMD_FLIGHTREC_UNREGISTER_CLIENT: {
          if (client_id != 0) engine.mark_graceful_unregister(client_id);
          send_reply(cfd, 0, nullptr, 0);
          break;
        }
        case DCMD_FLIGHTREC_HEARTBEAT: {
          if (client_id != 0) engine.touch_heartbeat(client_id);
          send_reply(cfd, 0, nullptr, 0);
          break;
        }
        case DCMD_FLIGHTREC_REGISTER_SCHEMA: {
          if (payload_buf.size() < sizeof(flightrec_reg_schema_t)) {
            send_reply(cfd, EINVAL, nullptr, 0);
            break;
          }
          flightrec_reg_schema_t req {};
          std::memcpy(&req, payload_buf.data(), sizeof(req));
          req.schema_id_out = engine.register_schema(req);
          send_reply(cfd, 0, &req, sizeof(req));
          break;
        }
        case DCMD_FLIGHTREC_REGISTER_CHANNEL: {
          if (payload_buf.size() < sizeof(flightrec_reg_channel_t)) {
            send_reply(cfd, EINVAL, nullptr, 0);
            break;
          }
          flightrec_reg_channel_t req {};
          std::memcpy(&req, payload_buf.data(), sizeof(req));
          req.channel_id_out = engine.register_channel(req);
          send_reply(cfd, 0, &req, sizeof(req));
          break;
        }
        case DCMD_FLIGHTREC_INJECT_FAULT: {
          if (payload_buf.size() < sizeof(flightrec_fault_req_t)) {
            send_reply(cfd, EINVAL, nullptr, 0);
            break;
          }
          flightrec_fault_req_t req {};
          std::memcpy(&req, payload_buf.data(), sizeof(req));
          if (req.offending_pid == 0 && peer_pid > 0) req.offending_pid = peer_pid;
          engine.inject_fault(req);
          send_reply(cfd, 0, nullptr, 0);
          break;
        }
        case DCMD_FLIGHTREC_SEAL_SNAPSHOT: {
          if (payload_buf.size() < sizeof(flightrec_seal_req_t)) {
            send_reply(cfd, EINVAL, nullptr, 0);
            break;
          }
          flightrec_seal_req_t req {};
          std::memcpy(&req, payload_buf.data(), sizeof(req));
          std::string reason(req.reason, strnlen(req.reason, sizeof(req.reason)));
          std::string snap = engine.seal_snapshot(reason.empty() ? "manual" : reason);
          std::memset(req.snapshot_path_out, 0, sizeof(req.snapshot_path_out));
          std::strncpy(req.snapshot_path_out, snap.c_str(),
                       sizeof(req.snapshot_path_out) - 1);
          send_reply(cfd, 0, &req, sizeof(req));
          break;
        }
        case DCMD_FLIGHTREC_GET_STATS: {
          flightrec_stats_t st {};
          engine.fill_stats(st);
          send_reply(cfd, 0, &st, sizeof(st));
          break;
        }
        default:
          send_reply(cfd, ENOTTY, nullptr, 0);
          break;
      }
    } else {
      // Every request gets a reply; without one the client blocks forever.
      send_reply(cfd, EINVAL, nullptr, 0);
    }
  }

  ::close(cfd);
  if (client_id != 0) {
    // On QNX the dispatch loop just stops, so no close_ocb runs at shutdown; closing
    // the session here must not look like the client crashed either.
    if (recorder_stopping) {
      engine.release_client_at_shutdown(client_id);
    } else {
      engine.handle_client_disconnect(client_id);
    }
  }
}

}  // namespace

bool device_usable(const std::string& device_path) {
  const std::string sock_path =
      device_path.empty() ? FLIGHTREC_POSIX_SOCK_PATH : device_path;
  struct sockaddr_un addr {};
  addr.sun_family = AF_UNIX;
  if (sock_path.size() >= sizeof(addr.sun_path)) {
    // strncpy would bind a truncated path that no client asks for.
    std::cerr << "[flightrec] Socket path is longer than " << sizeof(addr.sun_path) - 1
              << " bytes: " << sock_path << "\n";
    return false;
  }
  std::strncpy(addr.sun_path, sock_path.c_str(), sizeof(addr.sun_path) - 1);

  // Unlinking a live socket would silently take over another daemon's clients.
  int probe = ::socket(AF_UNIX, SOCK_STREAM, 0);
  if (probe >= 0) {
    const bool live =
        ::connect(probe, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) == 0;
    ::close(probe);
    if (live) {
      std::cerr << "[flightrec] Another flightrec_daemon is already serving " << sock_path
                << "; stop it or pass a different --device\n";
      return false;
    }
  }
  return true;
}

int run_flightrec_server(FlightRecEngine& engine,
                         const std::string& device_path,
                         int ipc_rt_priority,
                         std::atomic<bool>& stop_flag) {
  (void)ipc_rt_priority;
  const std::string sock_path =
      device_path.empty() ? FLIGHTREC_POSIX_SOCK_PATH : device_path;
  // Checked again: another daemon may have started since main() asked.
  if (!device_usable(device_path)) return EXIT_FAILURE;

  struct sockaddr_un addr {};
  addr.sun_family = AF_UNIX;
  std::strncpy(addr.sun_path, sock_path.c_str(), sizeof(addr.sun_path) - 1);

  ::unlink(sock_path.c_str());
  int lfd = ::socket(AF_UNIX, SOCK_STREAM, 0);
  if (lfd < 0) {
    std::perror("[flightrec] socket");
    return EXIT_FAILURE;
  }

  if (::bind(lfd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) < 0 ||
      ::listen(lfd, 16) < 0) {
    std::perror("[flightrec] bind/listen");
    ::close(lfd);
    return EXIT_FAILURE;
  }

  std::cout << "[flightrec] POSIX verification transport active at " << sock_path
            << " (mirrors QNX 8.0 /dev/flightrec protocol)\n";

  // 100 ms watchdog thread (mirrors QNX CLOCK_MONOTONIC timer pulse)
  std::thread wd_thread([&]() {
    while (!stop_flag.load(std::memory_order_acquire)) {
      std::this_thread::sleep_for(std::chrono::milliseconds(100));
      engine.check_watchdogs();
    }
  });

  // Finished sessions are joined as we go: an unjoined thread keeps its whole stack,
  // so every `flightrec_ctl status` used to leak one for the life of the daemon.
  struct Worker {
    std::thread thread;
    std::shared_ptr<std::atomic<bool>> done;
  };
  std::vector<Worker> workers;
  auto reap = [&workers]() {
    for (auto it = workers.begin(); it != workers.end();) {
      if (it->done->load(std::memory_order_acquire)) {
        it->thread.join();
        it = workers.erase(it);
      } else {
        ++it;
      }
    }
  };
  while (!stop_flag.load(std::memory_order_acquire)) {
    reap();
    struct pollfd pfd { lfd, POLLIN, 0 };
    int rc = ::poll(&pfd, 1, 100);
    if (rc <= 0) continue;
    int cfd = ::accept(lfd, nullptr, nullptr);
    if (cfd < 0) continue;
    auto done = std::make_shared<std::atomic<bool>>(false);
    workers.push_back(Worker{std::thread([cfd, &engine, &stop_flag, done]() {
                               handle_client_session(cfd, engine, stop_flag);
                               done->store(true, std::memory_order_release);
                             }),
                             done});
  }

  ::close(lfd);
  ::unlink(sock_path.c_str());
  for (auto& w : workers) {
    if (w.thread.joinable()) w.thread.join();
  }
  if (wd_thread.joinable()) wd_thread.join();
  return EXIT_SUCCESS;
}

}  // namespace flightrec

#endif
