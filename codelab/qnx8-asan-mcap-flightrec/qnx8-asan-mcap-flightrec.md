id: qnx8-asan-mcap-flightrec
title: Catching Memory Bugs & Crashes in QNX 8.0 Resource Managers with ASan, UBSan & Foxglove MCAP
summary: Learn how to instrument QNX 8.0 C/C++ resource managers with AddressSanitizer and UBSan in QEMU, detect abrupt client crashes via microkernel disconnect pulses, and seal crash-safe Foxglove MCAP flight recordings.
categories: Debugging, Real-Time Systems
tags: intermediate
platforms: QEMU, Raspberry Pi 5
published: 2026-12-10
featured: false
status: published
authors: QNX-MCAP Contributors
feedback_link: https://github.com/qnx/codelabs/issues

# Catching Memory Bugs & Crashes in QNX 8.0 Resource Managers with ASan, UBSan & Foxglove MCAP

## Overview
Duration: 3:00

Safety-critical robotics and automotive software on **QNX OS 8.0** relies on isolated user-space processes communicating through **resource managers** (`/dev/*`). Even with microkernel fault isolation, two classic engineering failures silently ruin field deployments:

1. **Memory corruption** (out-of-bounds reads, stack/heap overflows, undefined shifts) inside C/C++ drivers or clients.
2. **Silent telemetry loss when an untrusted process crashes** (`SIGSEGV` / `kill -9`), leaving half-written log files with no record of what happened right before the fault.

In this codelab, you will use **QNX SDP 8.0** in **QEMU** (no physical board required) to:

- Compile a QNX 8.0 resource manager and client with **AddressSanitizer (`-fsanitize=address`)** and **UndefinedBehaviorSanitizer (`-fsanitize=undefined`)** using `qcc`/`q++`.
- Trigger an intentional out-of-bounds bug and interpret the live QNX ASan report.
- Catch an abrupt client crash (`SIGSEGV` / `kill -9`) inside a QNX resource manager via `io_funcs.close_ocb` (driven by the Neutrino kernel's `_PULSE_CODE_DISCONNECT`).
- Seal a crash-safe, CRC32-verified **Foxglove MCAP** black-box flight recording and inspect it in **Foxglove Studio**.

### What you'll need

- A **myQNX** account with a free non-commercial **[QNX Everywhere](https://www.qnx.com/products/everywhere/)** SDP 8.0 license.
- An Ubuntu 22.04/24.04 Linux host or **Windows 11 with WSL2 (Ubuntu)** and QEMU (`qemu-system-x86_64`).
- Basic familiarity with C/C++17, CMake or Make, and SSH.
- Optional: **[Foxglove Studio](https://foxglove.dev/download)** (free desktop/web app) to inspect `.mcap` recordings in 3D.

---

## Step 1: Prepare Your QNX 8.0 SDP & QEMU Target
Duration: 8:00

First, activate your QNX SDP 8.0 toolchain environment on your Linux/WSL2 host:

```bash
source ~/qnx800/qnxsdp-env.sh
q++ --version
```

You should see GCC 12.x targeting QNX Neutrino 8.0 (`q++`).

Next, create and boot an x86\_64 QEMU target image (if you do not already have a QSTI QEMU image):

```bash
mkdir -p ~/qnx-qemu && cd ~/qnx-qemu
# Root SSH login needs a key baked into the image (deploy_and_demo_qnx.sh uses it)
[ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519
mkqnximage --type=qemu --arch=x86_64 --ssh-ident=$HOME/.ssh/id_ed25519.pub --build
```

Launch QEMU with SSH (`2222 -> 22`) and live telemetry (`9876 -> 9876`) port forwarding:

```bash
qemu-system-x86_64 \
  --enable-kvm -cpu host \
  -smp 4 -m 4G \
  -drive file=output/disk-qemu.vmdk,if=ide,id=drv0 \
  -kernel output/ifs.bin \
  -netdev user,id=net0,hostfwd=tcp::2222-:22,hostfwd=tcp::9876-:9876 \
  -device virtio-net-pci,netdev=net0 \
  -nographic -serial mon:stdio
```

> **Note:** On WSL2 without `/dev/kvm` permissions, omit `--enable-kvm` and pass `-cpu qemu64`. Verify connectivity from a second terminal with `ssh -p 2222 qnxuser@127.0.0.1 uname -a`.

---

## Step 2: Instrument a QNX 8.0 Binary with AddressSanitizer & UBSan
Duration: 10:00

`qcc` and `q++` accept `-fsanitize=address,undefined`. The sanitizer runtimes, `libasan.so.8` and `libubsan.so.1`, come with the SDP package **`com.qnx.qnx800.target.tools.cpp`** (version 12.2.0.01008 or later). Check that your installation has them, and install or update that package in the QNX Software Center if it does not:

```bash
ls $QNX_TARGET/x86_64/lib/libasan.so.8 $QNX_TARGET/x86_64/lib/libubsan.so.1
```

The companion `buggy_sensor.cpp` in this folder simulates a malformed telemetry packet overflowing a fixed label field. With `--ubsan` it triggers a signed integer overflow instead:

```cpp
// Codelab Step 2 companion reproducer:
//   - Default: intentional 5-byte heap-buffer-overflow trapped by AddressSanitizer
//   - `--ubsan`: intentional signed integer overflow trapped by UBSan
//
// Build for QNX 8.0 x86_64:
//   q++ -Vgcc_ntox86_64 -std=c++17 -g -O1 -fsanitize=address,undefined \
//       -fno-omit-frame-pointer buggy_sensor.cpp -o buggy_sensor_asan -lasan -lubsan   (run: on -ad ./buggy_sensor_asan)

#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstring>

struct TelemetryPacket {
  uint32_t channel;
  char     label[16];
};

int main(int argc, char** argv) {
  if (argc > 1 && std::strcmp(argv[1], "--ubsan") == 0) {
    // Intentional signed integer overflow (trapped by -fsanitize=undefined)
    volatile int32_t tick_us = INT32_MAX - 10;
    int32_t next_tick = tick_us + 50;
    std::printf("Next tick=%d\n", next_tick);
    return 0;
  }

  const char* incoming = (argc > 1) ? argv[1] : "QNX8_OVERFLOW_PAYLOAD";
  const size_t len = std::strlen(incoming);

  auto* pkt = new TelemetryPacket();
  pkt->channel = 1;
  // Intentional heap-buffer-overflow (21 bytes into 16-byte label field,
  // overflowing 5 bytes past the 20-byte TelemetryPacket allocation)
  std::memcpy(pkt->label, incoming, len);
  std::printf("Channel %u label=%.16s\n", pkt->channel, pkt->label);
  delete pkt;
  return 0;
}
```

Cross-compile with ASan + UBSan for QNX 8.0 `x86_64`. Two things differ from Linux, and both showed up on a real QNX OS 8.0 target:

- `q++` does not link the sanitizer runtimes for you. Without `-lasan -lubsan` the link fails with `undefined reference to '__asan_init'`.
- The QNX ASan runtime will not start with address-space layout randomization on (`This sanitizer is not compatible with enabled ASLR`). Launch the binary with `on -ad`, which starts it with ASLR disabled.

```bash
q++ -Vgcc_ntox86_64 -std=c++17 -g -O1 \
    -fsanitize=address,undefined -fno-omit-frame-pointer \
    buggy_sensor.cpp -o buggy_sensor_asan -lasan -lubsan

scp -P 2222 buggy_sensor_asan \
    $QNX_TARGET/x86_64/lib/libasan.so.8 $QNX_TARGET/x86_64/lib/libubsan.so.1 \
    root@127.0.0.1:/tmp/
ssh -p 2222 root@127.0.0.1 \
    'cd /tmp && LD_LIBRARY_PATH=/tmp:/usr/lib:/lib on -ad ./buggy_sensor_asan'
```

Output from QNX OS 8.0 x86_64 in QEMU (Dec 10 2026), shadow map trimmed:

```text
=================================================================
==1126421==ERROR: AddressSanitizer: heap-buffer-overflow on address 0x00000ae00b94 at pc 0x00010006433e bp 0x000000081c30 sp 0x0000000813d8
WRITE of size 21 at 0x00000ae00b94 thread T0
    #0 0x10006433d  (/data/var/tmp/libasan.so.8+0x2833d)
    #1 0x80498b0  (/data/var/tmp/buggy_sensor_asan+0x18b0)
    #2 0x8049645  (/data/var/tmp/buggy_sensor_asan+0x1645)

0x00000ae00b94 is located 0 bytes to the right of 20-byte region [0x00000ae00b80,0x00000ae00b94)
allocated by thread T0 here:
    #0 0x10009279f  (/data/var/tmp/libasan.so.8+0x5679f)
    #1 0x100cfc11f  (/system/lib/libc++.so.2+0xe111f)
    #2 0x80497bc  (/data/var/tmp/buggy_sensor_asan+0x17bc)
    #3 0x8049645  (/data/var/tmp/buggy_sensor_asan+0x1645)

SUMMARY: AddressSanitizer: heap-buffer-overflow (/data/var/tmp/libasan.so.8+0x2833d)
=>0x0003015c0170: 00 00[04]fa fa fa fa fa fa fa fa fa fa fa fa fa
==1126421==ABORTING
```

ASan stops the process at the 21-byte write into the 20-byte `TelemetryPacket`, before the bad label is printed; the rest of the system keeps running. The target has no symbolizer, so frames are printed as offsets. Resolve them on the host with the cross `addr2line`:

```bash
ntox86_64-addr2line -Cfpe buggy_sensor_asan 0x18b0 0x17bc
# main at buggy_sensor.cpp:35   <- the memcpy
# main at buggy_sensor.cpp:31   <- the new TelemetryPacket
```

The same binary with `--ubsan` reports the overflow and carries on, because UBSan recovers by default:

```text
# on -ad ./buggy_sensor_asan --ubsan
buggy_sensor.cpp:23:35: runtime error: signed integer overflow: 2147483637 + 50 cannot be represented in type 'int'
Next tick=-2147483609
```

Add `-fno-sanitize-recover=undefined` to make UBSan abort instead.

### No sanitizer runtime? Two checks that need none

If you cannot install the runtime, two checks still work on every SDP 8.0 installation. `make QNX=1 buggy_sensor_ubsan buggy_sensor` builds both binaries below (plain `make QNX=1` also builds the ASan one).

**UBSan in trap mode.** `-fsanitize-undefined-trap-on-error` compiles each check into a trap instruction, so no `libubsan.so` is needed; a violation raises `SIGILL`:

```bash
q++ -Vgcc_ntox86_64 -std=c++17 -g -O1 -fsanitize=undefined -fsanitize-undefined-trap-on-error \
    buggy_sensor.cpp -o buggy_sensor_ubsan
```

**`librcheck`**, QNX's malloc-checking library, ships with every SDP 8.0 (`$QNX_TARGET/x86_64/usr/lib/librcheck.so.1`). Build the reproducer without instrumentation and preload the library; `MALLOC_CKACCESS=1` checks `memcpy`/`str*` calls against the real allocation size, and `MALLOC_ACTION=1` aborts on the first error:

```bash
q++ -Vgcc_ntox86_64 -std=c++17 -g -O0 buggy_sensor.cpp -o buggy_sensor
scp -P 2222 buggy_sensor buggy_sensor_ubsan "$QNX_TARGET/x86_64/usr/lib/librcheck.so.1" root@127.0.0.1:/tmp/
```

Output from QNX OS 8.0 x86_64 in QEMU (Dec 10 2026):

```text
# cd /tmp && ln -sf librcheck.so.1 librcheck.so && export LD_LIBRARY_PATH=/tmp
# ./buggy_sensor                       # no checking: the overflow goes unnoticed
Channel 1 label=QNX8_OVERFLOW_PA
exit status 0
# ./buggy_sensor_ubsan --ubsan         # signed overflow -> trap
Illegal instruction (core dumped)
exit status 132
# LD_PRELOAD=librcheck.so MALLOC_FILLAREA=1 MALLOC_CKACCESS=1 MALLOC_ACTION=1 ./buggy_sensor SHORT
Channel 1 label=SHORT                  # in-bounds control run is clean
exit status 0
# LD_PRELOAD=librcheck.so MALLOC_FILLAREA=1 MALLOC_CKACCESS=1 MALLOC_ACTION=1 ./buggy_sensor
Abort (core dumped)                    # stopped inside memcpy, before the bad label is printed
exit status 134
```

`scripts/verify_qnx_phase2.sh` runs the ASan path when `libasan.so.8` is in `$QNX_TARGET`, and these two checks otherwise.

### Useful `ASAN_OPTIONS` on QNX 8.0

| Option | Effect on QNX 8.0 Target |
| :--- | :--- |
| `halt_on_error=1` | Stop on the first memory violation instead of continuing |
| `detect_stack_use_after_return=1` | Catch dangling pointers to popped stack frames |
| `log_path=/tmp/asan.log` | Persist sanitizer diagnostics when running headless daemons |

---

## Step 3: Detect Abrupt Client Crashes in a QNX Resource Manager
Duration: 10:00

Sanitizers catch bugs during testing, but what happens in production when an untrusted AI or perception process crashes with `SIGSEGV` or `kill -9`?

In QNX Neutrino, **every open file descriptor to `/dev/flightrec` corresponds to an Open Control Block (OCB)** tracked by the microkernel. The moment a client process terminates for *any* reason — even `kill -9` — the kernel delivers `_PULSE_CODE_DISCONNECT` to the resource manager's channel, which automatically invokes your `io_funcs.close_ocb` handler.

You can distinguish a **graceful shutdown** from a **fatal crash** in ~15 lines of C++:

1. Clients send a custom `devctl()` command `DCMD_FLIGHTREC_UNREGISTER_CLIENT` before calling `close(fd)` on normal exit, setting `ClientRecord::graceful_close = true` inside the engine state table keyed by `ocb->client_id`.
2. In `io_funcs.close_ocb`, if `ocb->client_id != 0` and `graceful_close` was never set, you have **kernel-guaranteed proof** that the client crashed:

```cpp
// Override io_funcs.close_ocb when attaching /dev/flightrec
int flightrec_close_ocb(resmgr_context_t* ctp,
                        void* reserved,
                        RESMGR_OCB_T* ocb) {
  if (ocb != nullptr && ocb->client_id != 0) {
    // If DCMD_FLIGHTREC_UNREGISTER_CLIENT was never called, emit a
    // FAULT_KERNEL_DISCONNECT marker and queue an async fsync-sealed MCAP snapshot
    // on the lower-priority writer thread!
    g_engine->handle_client_disconnect(ocb->client_id);
    ocb->client_id = 0;
  }
  return iofunc_close_ocb_default(ctp, reserved, &ocb->hdr);
}
```

Notice that you do **not** hijack `_PULSE_CODE_DISCONNECT` via `pulse_attach()` when using the QNX resource manager framework — letting `resmgr` dispatch `_PULSE_CODE_DISCONNECT` into `io_funcs.close_ocb` guarantees proper OCB locking and cleanup.

### Adding a 100 ms Kernel Timer Pulse Watchdog

What if an AI process doesn't crash, but silently deadlocks? Attach a periodic `CLOCK_MONOTONIC` timer pulse directly to the same `dispatch_t` loop:

```cpp
int pulse_code = pulse_attach(dpp, MSG_FLAG_ALLOC_PULSE, 0,
                              flightrec_watchdog_pulse, nullptr);
int self_coid  = message_connect(dpp, MSG_FLAG_SIDE_CHANNEL);

struct sigevent sev {};
SIGEV_PULSE_INIT(&sev, self_coid, SIGEV_PULSE_PRIO_INHERIT, pulse_code, 0);

timer_t wd_timer {};
timer_create(CLOCK_MONOTONIC, &sev, &wd_timer);

struct itimerspec its {};
its.it_value.tv_nsec    = 100000000L; // 100 ms initial
its.it_interval.tv_nsec = 100000000L; // 100 ms periodic
timer_settime(wd_timer, 0, &its, nullptr);
```

---

## Step 4: Port & Build Foxglove MCAP for QNX 8.0
Duration: 8:00

Next, build the **[Foxglove MCAP](https://github.com/foxglove/mcap)** QNX 8.0 port (`ports/mcap`) and `/dev/flightrec` binaries:

```bash
source ~/qnx800/qnxsdp-env.sh

# 1. Fetch pinned upstream foxglove/mcap and apply QNX 8.0 patch
./scripts/fetch_mcap.sh

# 2. Cross-compile ports/mcap + /dev/flightrec for QNX 8.0 x86_64 (QEMU)
./scripts/build_qnx.sh x86_64
```

What the QNX 8.0 patch (`ports/mcap/patches/0001-qnx8-aarch64-crc32.patch`) adds:

- **AArch64 Hardware CRC32 Syspage Detection (`crc32.hpp`):** Includes `<sys/syspage.h>` on QNX ARM64 targets and checks `SYSPAGE_ENTRY(cpuinfo)->flags & AARCH64_CPU_FLAG_CRC32` when exposed by the SDP headers (and respects `-march=armv8.1-a` / `__ARM_FEATURE_CRC32` at compile time).

And on top of the port, `/dev/flightrec` adds:

- **Zero-Allocation Ring Separation:** High-priority `SCHED_FIFO` IPC handlers push into a pre-allocated ring buffer; a lower-priority writer thread serializes `.mcap` chunks and handles async `fsync()`-durable snapshot sealing.

---

## Step 5: Trigger a Live AI Crash & Inspect the Sealed MCAP in Foxglove Studio
Duration: 8:00

Deploy the QNX 8.0 binaries into your running QEMU VM and execute the fault-injection sequence:

```bash
./scripts/deploy_and_demo_qnx.sh
```

Inside QNX 8.0 QEMU, this runs four isolated processes:

1. `flightrec_daemon` — owns `/dev/flightrec` (`SCHED_FIFO` IPC prio 20, MCAP writer prio 10).
2. `veh_ctrl` — safety-critical vehicle controller (`SCHED_FIFO` prio 24, enforces 14 m/s speed envelope & 350 ms AI freshness deadline).
3. `perception_sim` — publishes 3D road corridor & dynamic obstacles (`foxglove.SceneUpdate`).
4. `ai_planner --fault-mode sequence` — cruises nominally, then injects a hallucinated `42.5 m/s` runaway command (clamped by `veh_ctrl`), then terminates abruptly (`_exit(139)`) without unregistering.

Verify directly from the QNX shell:

```bash
# Query live JSON telemetry right from the resource manager!
cat /dev/flightrec

# Inspect typed devctl() counters
/tmp/qnx_mcap/flightrec_ctl status
```

Then inspect the sealed `.mcap` recordings on your host:

```bash
# Run the AI Post-Mortem Incident Analyzer
python3 host/ai_postmortem.py recordings/qnx8-run/flightrec_live_*.mcap \
  --json-out recordings/qnx8-run/report.json \
  --md-out   recordings/qnx8-run/report.md

# Stream live or replay directly into Foxglove Studio (ws://127.0.0.1:8765)
# and open the built-in Mission Control Dashboard (http://127.0.0.1:8080)
python3 host/foxglove_bridge.py \
  --replay recordings/qnx8-run/flightrec_live_*.mcap \
  --report-json recordings/qnx8-run/report.json
```

Open **Foxglove Studio** -> **Open Connection** -> **Foxglove WebSocket** -> `ws://127.0.0.1:8765` (or simply drag and drop any `incident_*.mcap` file into Foxglove Studio) to watch the 3D ego vehicle shift from **emerald (`NOMINAL`)** to **amber (`ENVELOPE_CLAMP`)** to **crimson (`SAFE_STOP_FALLBACK`)** right up to the exact millisecond the untrusted AI crashed. Import `host/foxglove_studio_layout.json` (**Layouts -> Import from file**) for the four-panel view below.

![QNX 8.0 recording in the 3D layout: the ego vehicle in ENVELOPE_CLAMP, clamped to 14.0 m/s, with the pedestrian ahead](img/qnx8-3d-envelope-clamp.png)

![The same recording 2 s later: SAFE_STOP_FALLBACK after the planner missed its 350 ms deadline](img/qnx8-3d-safe-stop.png)

These two frames are from a real QNX 8.0 recording (`flightrec_live_*.mcap`, LZ4 chunks), opened in [Lichtblick](https://github.com/lichtblick-suite/lichtblick) 1.31, the open-source continuation of Foxglove Studio, which reads the same layout file. The Mission Control dashboard served by `foxglove_bridge.py` shows the same run:

![Mission Control dashboard replaying the QNX 8.0 recording: SAFE_CONTAINED, 674 messages, 11 CRC-checked LZ4 chunks](img/mission-control.png)

---

## Congratulations!
Duration: 1:00

You have built and verified a complete QNX OS 8.0 debugging and black-box recording pipeline in QEMU:

- **Compile-time & runtime safety:** Caught a heap-buffer-overflow and a signed overflow on QNX 8.0 with `-fsanitize=address,undefined` (linked with `-lasan -lubsan`, run under `on -ad`), and the same bugs without the sanitizer runtime using UBSan trap mode and `librcheck`.
- **Microkernel fault detection:** Used QNX `io_funcs.close_ocb` (`_PULSE_CODE_DISCONNECT`) and `SIGEV_PULSE` timer watchdogs to catch both crashes and deadlocks deterministically.
- **Industry-standard black-box telemetry:** Ported **Foxglove MCAP** to QNX 8.0 and sealed CRC32-verified, `fsync()`-durable `.mcap` snapshots viewable directly in Foxglove Studio.

### Next Steps

- Harden the process boundaries with `secpolcompile -o secpol.bin flightrec/qnx/flightrec.secpol` so `ai_planner` cannot touch hardware or elevate scheduling priority.
- Cross-compile `ports/mcap` for `aarch64le` (`./scripts/build_qnx.sh aarch64le`) and deploy on a Raspberry Pi 5 with hardware sensors.

> **Verification note:** Every step, including the AddressSanitizer and UBSan runs, UBSan trap mode and the `librcheck` check, was run on QNX OS 8.0 x86_64 in QEMU/KVM on Dec 10 2026, with SDP 8.0 and `com.qnx.qnx800.target.tools.cpp` 12.2.0.01008.
