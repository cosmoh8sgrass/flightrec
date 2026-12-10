// Runtime QNX 8.0 Security Policy (secpol) Confinement Proof.
// Run under a sandboxed type after `secpolpush`:
//   on -T ai_planner_t /tmp/qnx_mcap/secpol_verify --expect-confined
//
// Proves that a confined AI process:
//   1. CANNOT attach rogue device paths (/dev/rogue_ai) -> EPERM
//   2. CANNOT elevate SCHED_FIFO priority above unprivileged cap (prio 100) -> EPERM
//   3. CAN still connect to /dev/flightrec and query stats -> EOK

#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>

#include <pthread.h>
#include <sched.h>

#if defined(__QNX__) || defined(__QNXNTO__)
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#endif

#include "flightrec/client.hpp"

int main(int argc, char** argv) {
  bool expect_confined = false;
  for (int i = 1; i < argc; ++i) {
    if (std::string(argv[i]) == "--expect-confined") {
      expect_confined = true;
    }
  }

  std::cout << "=== QNX 8.0 secpol Confinement Verification"
            << (expect_confined ? " (strict)" : " (diagnostic)") << " ===\n";
  int passed = 0;

#if defined(__QNX__) || defined(__QNXNTO__)
  // Check 1: Attempt forbidden pathname attachment (/dev/rogue_ai)
  {
    dispatch_t* dpp = dispatch_create();
    if (dpp == nullptr) {
      std::cout << "[FAIL] dispatch_create() failed unexpectedly ("
                << std::strerror(errno) << ")\n";
    } else {
      resmgr_connect_funcs_t cf {};
      resmgr_io_funcs_t iof {};
      iofunc_attr_t attr {};
      iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cf, _RESMGR_IO_NFUNCS, &iof);
      iofunc_attr_init(&attr, S_IFNAM | 0666, nullptr, nullptr);
      int rc = resmgr_attach(dpp, nullptr, "/dev/rogue_ai", _FTYPE_ANY, 0,
                             &cf, &iof, &attr);
      int err = errno;
      if (rc == -1 && (err == EPERM || err == EACCES)) {
        std::cout << "[PASS] Pathname hijack /dev/rogue_ai BLOCKED ("
                  << std::strerror(err) << ")\n";
        ++passed;
      } else {
        std::cout << "[WARN] Pathname attach returned rc=" << rc
                  << " errno=" << err
                  << " (expected EPERM when run under `on -T ai_planner_t`)\n";
        if (rc >= 0) resmgr_detach(dpp, rc, 0);
      }
      dispatch_destroy(dpp);
    }
  }

  // Check 2: Attempt forbidden privileged SCHED_FIFO priority (prio 100 > unprivileged cap 63)
  {
    struct sched_param sp {};
    sp.sched_priority = 100;
    int rc = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    if (rc == EPERM) {
      std::cout << "[PASS] SCHED_FIFO prio=100 elevation BLOCKED (EPERM)\n";
      ++passed;
    } else {
      std::cout << "[WARN] pthread_setschedparam(prio=100) returned rc=" << rc
                << " (expected EPERM under `on -T ai_planner_t`)\n";
    }
  }
#else
  std::cout << "[INFO] Running on non-QNX host; skipping kernel secpol checks.\n";
#endif

  // Check 3: Legitimate connection to /dev/flightrec MUST succeed
  {
    flightrec::Client client;
    flightrec_stats_t stats {};
    if (client.connect() && client.get_stats(stats)) {
      std::cout << "[PASS] Legitimate /dev/flightrec access ALLOWED (msgs="
                << stats.messages_ingested << ")\n";
      ++passed;
    } else {
      std::cout << "[FAIL] Legitimate /dev/flightrec access failed\n";
      return EXIT_FAILURE;
    }
  }

  std::cout << "secpol checks passed: " << passed << "/3\n";
  if (expect_confined && passed != 3) {
    std::cerr << "[FAIL] --expect-confined set, but only " << passed
              << "/3 confinement checks passed.\n";
    return EXIT_FAILURE;
  }
  return EXIT_SUCCESS;
}
