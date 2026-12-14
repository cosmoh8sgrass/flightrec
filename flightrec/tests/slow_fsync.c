// LD_PRELOAD shim for test_posix_daemon.py. Every fsync() takes SLOW_FSYNC_MS longer,
// which is how a slow or busy disk looks to the recorder.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

int fsync(int fd) {
  static int (*real_fsync)(int);
  if (!real_fsync) real_fsync = (int (*)(int))dlsym(RTLD_NEXT, "fsync");
  const char* ms = getenv("SLOW_FSYNC_MS");
  if (ms) {
    const long v = atol(ms);
    const struct timespec delay = {v / 1000, (v % 1000) * 1000000L};
    nanosleep(&delay, NULL);
  }
  return real_fsync(fd);
}
