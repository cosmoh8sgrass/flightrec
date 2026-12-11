// Native QNX Neutrino RTOS 8.0 Resource Manager for /dev/flightrec.
//
// QNX-specific kernel/OS mechanisms exercised here:
//   1. Pathname space attachment via dispatch_create_channel() + resmgr_attach("/dev/flightrec")
//   2. Custom OCB (flightrec_ocb_t) via iofunc_funcs_t (ocb_calloc/ocb_free)
//   3. Kernel-guaranteed crash detection: io_funcs.close_ocb() invoked by the
//      microkernel's _PULSE_CODE_DISCONNECT when any client terminates abruptly
//      (kill -9 / SIGSEGV) without calling DCMD_FLIGHTREC_UNREGISTER_CLIENT
//   4. Typed devctl() IPC (__DIOT / __DIOF / __DIOTF / __DION) with full-message
//      resmgr_msgread() / SETIOV scatter-gather replies for large JSON schemas
//   5. Deterministic 100 ms kernel timer pulse (pulse_attach + SIGEV_PULSE_INIT +
//      timer_create(CLOCK_MONOTONIC)) for AI-planner stall/watchdog detection
//   6. Client-driven priority: the receive thread inherits each sender's priority
//      (message-driven priority inheritance), so veh_ctrl's messages are handled at
//      its priority and the untrusted planner's at the planner's. Handling a message
//      only copies it into the ring; disk I/O stays on the lower-priority writer.

#if defined(__QNX__) || defined(__QNXNTO__)

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <new>
#include <string>
#include <vector>

#include <devctl.h>
#include <pthread.h>
#include <sched.h>
#include <sys/neutrino.h>
#include <sys/siginfo.h>
#include <sys/syspage.h>
#include <time.h>
#include <unistd.h>

// Must define IOFUNC_OCB_T and include <sys/iofunc.h> BEFORE <sys/dispatch.h>
// so RESMGR_OCB_T resolves to struct flightrec_ocb_s (not void).
struct flightrec_ocb_s;
#define IOFUNC_OCB_T struct flightrec_ocb_s

#include <sys/iofunc.h>
#include <sys/dispatch.h>

#include "flightrec/protocol.h"
#include "flightrec_engine.hpp"

struct flightrec_ocb_s {
  iofunc_ocb_t hdr;
  uint32_t     client_id;
  pid_t        client_pid;
  char         client_name[FLIGHTREC_MAX_NAME_LEN];
  unsigned     prio_samples;
  int          sender_prio;
  int          handled_prio;
  char         read_snapshot[2048];
  size_t       read_snapshot_len;
};

namespace flightrec {
namespace {

FlightRecEngine* g_engine = nullptr;
std::atomic<bool>* g_stop_flag = nullptr;

uint64_t qnx_realtime_ns() {
  struct timespec ts {};
  clock_gettime(CLOCK_REALTIME, &ts);
  return static_cast<uint64_t>(ts.tv_sec) * 1000000000ULL +
         static_cast<uint64_t>(ts.tv_nsec);
}

flightrec_ocb_s* flightrec_ocb_calloc(resmgr_context_t* ctp,
                                      IOFUNC_ATTR_T* attr) {
  (void)attr;
  auto* ocb = new (std::nothrow) flightrec_ocb_s();
  if (!ocb) return nullptr;
  std::memset(ocb, 0, sizeof(*ocb));
  if (ctp != nullptr) {
    ocb->client_pid = ctp->info.pid;
  }
  return ocb;
}

void flightrec_ocb_free(flightrec_ocb_s* ocb) {
  delete ocb;
}

// Fired automatically by QNX resmgr when a client closes its fd OR dies
// unexpectedly (kernel delivers _PULSE_CODE_DISCONNECT to our channel).
int flightrec_close_ocb(resmgr_context_t* ctp,
                        void* reserved,
                        RESMGR_OCB_T* ocb) {
  // Printed here, not in flightrec_write(), so no log I/O lands on a client's send path.
  if (ocb != nullptr && ocb->prio_samples > 0) {
    std::cout << "[flightrec] Priority inheritance: '" << ocb->client_name << "' (pid "
              << ocb->client_pid << ") sent at priority " << ocb->sender_prio
              << "; /dev/flightrec handled it at priority " << ocb->handled_prio
              << " (lowest of its first " << ocb->prio_samples << " messages)\n"
              << std::flush;
  }
  if (g_engine != nullptr && ocb != nullptr && ocb->client_id != 0) {
    g_engine->handle_client_disconnect(ocb->client_id);
    ocb->client_id = 0;
  }
  return iofunc_close_ocb_default(ctp, reserved, &ocb->hdr);
}

// `cat /dev/flightrec` returns live JSON recorder telemetry.
int flightrec_read(resmgr_context_t* ctp, io_read_t* msg, RESMGR_OCB_T* ocb) {
  int status = iofunc_read_verify(ctp, msg, &ocb->hdr, nullptr);
  if (status != EOK) return status;
  if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) return ENOSYS;

  if (ocb->hdr.offset == 0 && g_engine != nullptr) {
    std::string json = g_engine->status_json();
    size_t n = std::min(json.size(), sizeof(ocb->read_snapshot) - 1);
    std::memcpy(ocb->read_snapshot, json.data(), n);
    ocb->read_snapshot[n] = '\0';
    ocb->read_snapshot_len = n;
  }

  size_t remaining = (ocb->hdr.offset < static_cast<off_t>(ocb->read_snapshot_len))
                         ? (ocb->read_snapshot_len - static_cast<size_t>(ocb->hdr.offset))
                         : 0;
  size_t nbytes = std::min<size_t>(remaining, _IO_READ_GET_NBYTES(msg));

  if (nbytes > 0) {
    SETIOV(ctp->iov, ocb->read_snapshot + ocb->hdr.offset, nbytes);
    _IO_SET_READ_NBYTES(ctp, nbytes);
    ocb->hdr.offset += static_cast<off_t>(nbytes);
    return _RESMGR_NPARTS(1);
  }
  _IO_SET_READ_NBYTES(ctp, 0);
  return _RESMGR_NPARTS(0);
}

// Fast-path telemetry message ingestion via write() / MsgSend().
// Measures pure in-handler IPC ingestion latency via QNX hardware ClockCycles()
// to prove disk/MCAP writer activity never stalls real-time publishers.
int flightrec_write(resmgr_context_t* ctp, io_write_t* msg, RESMGR_OCB_T* ocb) {
  const uint64_t cyc_start = ClockCycles();
  int status = iofunc_write_verify(ctp, msg, &ocb->hdr, nullptr);
  if (status != EOK) return status;
  if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) return ENOSYS;

  const size_t nbytes = _IO_WRITE_GET_NBYTES(msg);
  if (nbytes < sizeof(flightrec_msg_hdr_t) ||
      nbytes > sizeof(flightrec_msg_hdr_t) + FLIGHTREC_MAX_PAYLOAD_LEN) {
    return EINVAL;
  }

  // Stack-allocated scratch buffer keeps the hot path heap-allocation free.
  uint8_t frame_buf[sizeof(flightrec_msg_hdr_t) + FLIGHTREC_MAX_PAYLOAD_LEN];
  ssize_t got = resmgr_msgread(ctp, frame_buf, nbytes, sizeof(msg->i));
  if (got != static_cast<ssize_t>(nbytes)) {
    return EIO;
  }

  flightrec_msg_hdr_t hdr {};
  std::memcpy(&hdr, frame_buf, sizeof(hdr));
  if (hdr.magic != FLIGHTREC_MSG_MAGIC ||
      sizeof(hdr) + hdr.payload_len != nbytes) {
    return EINVAL;
  }

  const uint64_t rx_ns = qnx_realtime_ns();
  int ingest_rc = EOK;
  if (g_engine != nullptr) {
    ingest_rc = g_engine->ingest_message(ocb->client_id, hdr, frame_buf + sizeof(hdr), rx_ns);
    const uint64_t cyc_delta = ClockCycles() - cyc_start;
    const uint64_t cps = SYSPAGE_ENTRY(qtime)->cycles_per_sec;
    const uint64_t dur_ns =
        (cps > 0) ? static_cast<uint64_t>((static_cast<double>(cyc_delta) * 1e9) /
                                          static_cast<double>(cps))
                  : 0;
    g_engine->record_ipc_latency_ns(dur_ns > 0 ? dur_ns : 1);
  }

  // Evidence for message-driven priority inheritance, taken after the timed section:
  // while handling this message the kernel should run this thread at the sender's
  // priority, not at --ipc-prio. Server boost can briefly raise it further when a
  // higher-priority client sends meanwhile, so keep the lowest of the first few.
  constexpr unsigned kPrioSamples = 8;
  if (ocb->prio_samples < kPrioSamples && ocb->client_id != 0) {
    struct sched_param sp {};
    int policy = 0;
    if (pthread_getschedparam(pthread_self(), &policy, &sp) == EOK) {
      const int running = sp.sched_curpriority;
      ocb->sender_prio = ctp->info.priority;
      ocb->handled_prio = (ocb->prio_samples == 0) ? running : std::min(ocb->handled_prio, running);
      ++ocb->prio_samples;
    }
  }

  // EAGAIN tells a client over its rate limit that this message was not recorded.
  if (ingest_rc != EOK) return ingest_rc;
  _IO_SET_WRITE_NBYTES(ctp, nbytes);
  return _RESMGR_NPARTS(0);
}

template <typename T>
int reply_devctl_struct(resmgr_context_t* ctp,
                        io_devctl_t* msg,
                        const T& out_data) {
  std::memset(&msg->o, 0, sizeof(msg->o));
  msg->o.ret_val = EOK;
  msg->o.nbytes = sizeof(T);
  SETIOV(&ctp->iov[0], &msg->o, sizeof(msg->o));
  // Thread-local caller buffers keep out_data alive until the framework replies.
  SETIOV(&ctp->iov[1], const_cast<T*>(&out_data), sizeof(T));
  return _RESMGR_NPARTS(2);
}

int flightrec_devctl(resmgr_context_t* ctp, io_devctl_t* msg, RESMGR_OCB_T* ocb) {
  int status = iofunc_devctl_default(ctp, msg, &ocb->hdr);
  if (status != _RESMGR_DEFAULT) {
    return status;
  }

  const uint32_t dcmd = static_cast<uint32_t>(msg->i.dcmd);
  const size_t in_bytes = msg->i.nbytes;

  switch (dcmd) {
    case DCMD_FLIGHTREC_REGISTER_CLIENT: {
      if (ocb->client_id != 0) return EALREADY;
      if (in_bytes < sizeof(flightrec_reg_client_t)) return EINVAL;
      flightrec_reg_client_t req {};
      if (resmgr_msgread(ctp, &req, sizeof(req), sizeof(msg->i)) !=
          static_cast<ssize_t>(sizeof(req))) {
        return EIO;
      }
      uint32_t cid = g_engine->register_client(req, static_cast<int32_t>(ocb->client_pid));
      ocb->client_id = cid;
      std::memcpy(ocb->client_name, req.client_name, sizeof(ocb->client_name));
      ocb->client_name[sizeof(ocb->client_name) - 1] = '\0';
      req.client_id_out = cid;
      req.client_pid = static_cast<int32_t>(ocb->client_pid);
      // Use a thread-local reply buffer so SETIOV pointer stays valid on return
      static thread_local flightrec_reg_client_t tl_reg_client;
      tl_reg_client = req;
      return reply_devctl_struct(ctp, msg, tl_reg_client);
    }

    case DCMD_FLIGHTREC_UNREGISTER_CLIENT: {
      if (ocb->client_id != 0) {
        g_engine->mark_graceful_unregister(ocb->client_id);
      }
      std::memset(&msg->o, 0, sizeof(msg->o));
      msg->o.ret_val = EOK;
      return _RESMGR_PTR(ctp, &msg->o, sizeof(msg->o));
    }

    case DCMD_FLIGHTREC_HEARTBEAT: {
      if (ocb->client_id != 0) {
        g_engine->touch_heartbeat(ocb->client_id);
      }
      std::memset(&msg->o, 0, sizeof(msg->o));
      msg->o.ret_val = EOK;
      return _RESMGR_PTR(ctp, &msg->o, sizeof(msg->o));
    }

    case DCMD_FLIGHTREC_REGISTER_SCHEMA: {
      if (in_bytes < sizeof(flightrec_reg_schema_t)) return EINVAL;
      static thread_local flightrec_reg_schema_t tl_schema;
      if (resmgr_msgread(ctp, &tl_schema, sizeof(tl_schema), sizeof(msg->i)) !=
          static_cast<ssize_t>(sizeof(tl_schema))) {
        return EIO;
      }
      tl_schema.schema_id_out = g_engine->register_schema(tl_schema);
      return reply_devctl_struct(ctp, msg, tl_schema);
    }

    case DCMD_FLIGHTREC_REGISTER_CHANNEL: {
      if (in_bytes < sizeof(flightrec_reg_channel_t)) return EINVAL;
      static thread_local flightrec_reg_channel_t tl_chan;
      if (resmgr_msgread(ctp, &tl_chan, sizeof(tl_chan), sizeof(msg->i)) !=
          static_cast<ssize_t>(sizeof(tl_chan))) {
        return EIO;
      }
      tl_chan.channel_id_out = g_engine->register_channel(tl_chan);
      return reply_devctl_struct(ctp, msg, tl_chan);
    }

    case DCMD_FLIGHTREC_INJECT_FAULT: {
      if (in_bytes < sizeof(flightrec_fault_req_t)) return EINVAL;
      flightrec_fault_req_t req {};
      if (resmgr_msgread(ctp, &req, sizeof(req), sizeof(msg->i)) !=
          static_cast<ssize_t>(sizeof(req))) {
        return EIO;
      }
      if (req.offending_pid == 0) {
        req.offending_pid = static_cast<int32_t>(ocb->client_pid);
      }
      g_engine->inject_fault(req);
      std::memset(&msg->o, 0, sizeof(msg->o));
      msg->o.ret_val = EOK;
      return _RESMGR_PTR(ctp, &msg->o, sizeof(msg->o));
    }

    case DCMD_FLIGHTREC_SEAL_SNAPSHOT: {
      if (in_bytes < sizeof(flightrec_seal_req_t)) return EINVAL;
      static thread_local flightrec_seal_req_t tl_seal;
      if (resmgr_msgread(ctp, &tl_seal, sizeof(tl_seal), sizeof(msg->i)) !=
          static_cast<ssize_t>(sizeof(tl_seal))) {
        return EIO;
      }
      std::string reason(tl_seal.reason, strnlen(tl_seal.reason, sizeof(tl_seal.reason)));
      std::string snap = g_engine->seal_snapshot(reason.empty() ? "manual" : reason);
      std::memset(tl_seal.snapshot_path_out, 0, sizeof(tl_seal.snapshot_path_out));
      std::strncpy(tl_seal.snapshot_path_out, snap.c_str(),
                   sizeof(tl_seal.snapshot_path_out) - 1);
      return reply_devctl_struct(ctp, msg, tl_seal);
    }

    case DCMD_FLIGHTREC_GET_STATS: {
      if (in_bytes < sizeof(flightrec_stats_t)) return EINVAL;
      static thread_local flightrec_stats_t tl_stats;
      g_engine->fill_stats(tl_stats);
      return reply_devctl_struct(ctp, msg, tl_stats);
    }

    default:
      return ENOTTY;
  }
}

// QNX kernel timer pulse callback (invoked every 100 ms by CLOCK_MONOTONIC timer).
int flightrec_watchdog_pulse(message_context_t* ctp,
                             int code,
                             unsigned flags,
                             void* handle) {
  (void)ctp;
  (void)code;
  (void)flags;
  (void)handle;
  if (g_engine != nullptr) {
    g_engine->check_watchdogs();
  }
  return 0;
}

}  // namespace

int run_flightrec_server(FlightRecEngine& engine,
                         const std::string& device_path,
                         int ipc_rt_priority,
                         std::atomic<bool>& stop_flag) {
  g_engine = &engine;
  g_stop_flag = &stop_flag;

  // SCHED_FIFO at --ipc-prio until the first message; from then on the kernel runs
  // this thread at the priority of the client whose message it is handling.
  struct sched_param sp {};
  sp.sched_priority = ipc_rt_priority;
  (void)pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);

  dispatch_t* dpp = dispatch_create_channel(-1, DISPATCH_FLAG_NOLOCK);
  if (dpp == nullptr) {
    std::perror("[flightrec] dispatch_create_channel");
    return EXIT_FAILURE;
  }

  resmgr_attr_t resmgr_attr {};
  resmgr_attr.nparts_max = 4;
  resmgr_attr.msg_max_size =
      sizeof(io_write_t) + sizeof(flightrec_msg_hdr_t) + FLIGHTREC_MAX_PAYLOAD_LEN;

  resmgr_connect_funcs_t connect_funcs {};
  resmgr_io_funcs_t io_funcs {};
  iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &connect_funcs,
                   _RESMGR_IO_NFUNCS, &io_funcs);
  io_funcs.read = flightrec_read;
  io_funcs.write = flightrec_write;
  io_funcs.devctl = flightrec_devctl;
  io_funcs.close_ocb = flightrec_close_ocb;

  static iofunc_funcs_t ocb_funcs = {
      _IOFUNC_NFUNCS,
      flightrec_ocb_calloc,
      flightrec_ocb_free,
  };
  static iofunc_mount_t mount {};
  mount.funcs = &ocb_funcs;

  iofunc_attr_t attr {};
  iofunc_attr_init(&attr, S_IFNAM | 0666, nullptr, nullptr);
  attr.mount = &mount;

  const std::string path =
      device_path.empty() ? FLIGHTREC_DEVICE_PATH : device_path;

  int res_id = resmgr_attach(dpp, &resmgr_attr, path.c_str(), _FTYPE_ANY, 0,
                             &connect_funcs, &io_funcs, &attr);
  if (res_id == -1) {
    std::perror("[flightrec] resmgr_attach");
    dispatch_destroy(dpp);
    return EXIT_FAILURE;
  }

  // Attach 100 ms QNX kernel timer pulse for client heartbeat watchdog
  int pulse_code = pulse_attach(dpp, MSG_FLAG_ALLOC_PULSE, 0,
                                flightrec_watchdog_pulse, nullptr);
  int self_coid = message_connect(dpp, MSG_FLAG_SIDE_CHANNEL);
  timer_t wd_timer {};
  bool timer_armed = false;
  if (pulse_code >= 0 && self_coid >= 0) {
    struct sigevent sev {};
    SIGEV_PULSE_INIT(&sev, self_coid, SIGEV_PULSE_PRIO_INHERIT, pulse_code, 0);
    if (timer_create(CLOCK_MONOTONIC, &sev, &wd_timer) == 0) {
      struct itimerspec its {};
      its.it_value.tv_nsec = 100000000L;     // 100 ms
      its.it_interval.tv_nsec = 100000000L;  // 100 ms periodic
      if (timer_settime(wd_timer, 0, &its, nullptr) == 0) {
        timer_armed = true;
      }
    }
  }

  dispatch_context_t* ctp = dispatch_context_alloc(dpp);
  if (ctp == nullptr) {
    std::perror("[flightrec] dispatch_context_alloc");
    if (timer_armed) timer_delete(wd_timer);
    if (self_coid >= 0) ConnectDetach(self_coid);
    resmgr_detach(dpp, res_id, 0);
    dispatch_destroy(dpp);
    return EXIT_FAILURE;
  }

  std::cout << "[flightrec] QNX 8.0 Resource Manager active at " << path
            << " (SCHED_FIFO prio=" << ipc_rt_priority
            << ", watchdog_pulse=" << (timer_armed ? "100ms" : "off")
            << ", cycles_per_sec=" << SYSPAGE_ENTRY(qtime)->cycles_per_sec
            << ")\n";

  while (!stop_flag.load(std::memory_order_acquire)) {
    dispatch_context_t* next = dispatch_block(ctp);
    if (next == nullptr) {
      if (errno == EINTR) continue;
      std::perror("[flightrec] dispatch_block");
      break;
    }
    ctp = next;
    dispatch_handler(ctp);
  }

  if (timer_armed) timer_delete(wd_timer);
  if (self_coid >= 0) ConnectDetach(self_coid);
  dispatch_context_free(ctp);
  resmgr_detach(dpp, res_id, 0);
  dispatch_destroy(dpp);
  return EXIT_SUCCESS;
}

}  // namespace flightrec

#endif  // defined(__QNX__) || defined(__QNXNTO__)
