# QNX SDP 8.0 Build, QEMU Deployment & Demo Guide

Step-by-step guide to build `qnx-mcap` + `/dev/flightrec` natively for **QNX OS 8.0**, run the multi-process crash-isolation demo inside **QEMU** (`x86_64` and optional `aarch64le`), inspect recordings in **Foxglove Studio / Lichtblick**, and verify everything cleanly.

---

## 1. Prerequisites (~15 minutes, one-time)

1. **Get a free QNX Everywhere Non-Commercial SDP 8.0 license:**
   - Sign in / register at [qnx.com/products/everywhere](https://www.qnx.com/products/everywhere/).
   - Install **QNX Software Development Platform (SDP) 8.0** into `~/qnx800` via QNX Software Center.
   - For the Codelab ASan/UBSan path, ensure **`com.qnx.qnx800.target.tools.cpp`** (12.2.0.01008+) is installed (provides `libasan.so.8` and `libubsan.so.1`; otherwise the scripts fall back to UBSan trap mode + QNX `librcheck`).
2. **Install host packages (Ubuntu / Debian / WSL2):**
   ```bash
   sudo apt update
   sudo apt install -y git cmake make build-essential python3 curl lz4 zstd qemu-system-x86 qemu-system-arm qemu-kvm openssh-client
   ```
3. **Install Foxglove Studio or Lichtblick (for 3D inspection):**
   - Download **[Lichtblick](https://github.com/lichtblick-suite/lichtblick)** or **[Foxglove Studio](https://foxglove.dev/download)**.

---

## 2. Clone & Cross-Compile for QNX 8.0 (with LZ4 + Zstd)

```bash
git clone https://github.com/cosmoh8sgrass/flightrec.git
cd flightrec

# Activate QNX SDP 8.0 toolchain (qcc, q++, mkqnximage, secpolcompile)
source ~/qnx800/qnxsdp-env.sh
q++ --version

# Cross-compile liblz4 1.10.0 + libzstd 1.5.6 + qnx-mcap + /dev/flightrec + upstream Catch2 tests
./scripts/build_qnx_compression.sh x86_64      # or `aarch64le` or `all`
```

Expected outputs in `build-qnx-x86_64/`:
- `mcap_qnx_tests` — 8-test MCAP validation & None/LZ4/Zstd benchmark suite
- `mcap_upstream_unit_tests` — upstream `foxglove/mcap` Catch2 suite (28 cases / 1,668 assertions on Linux CI; up to 27 non-Linux cases on QNX)
- `qnx_mcap_info` — native QNX 8.0 MCAP inspector & real IEEE CRC32 chunk verifier
- `flightrec_daemon` — native QNX 8.0 `/dev/flightrec` Resource Manager
- `flightrec_ctl` — `devctl()` CLI control utility (`status`, `watch`, `seal`, `fault`)
- `veh_ctrl`, `perception_sim`, `ai_planner` — simulated robotics/AV stack
- `secpol_verify`, `secpol.bin` — reference security policy & diagnostic binary

To verify the standalone `qnx-ports/build-files` recursive Make recipe directly into a staging root:
```bash
make -C ports/mcap install USE_INSTALL_ROOT=true INSTALL_ROOT_nto=/tmp/qnx-mcap-stage JLEVEL=$(nproc)
```

---

## 3. Boot QNX 8.0 in QEMU

```bash
source ~/qnx800/qnxsdp-env.sh
mkdir -p ~/qnx-qemu && cd ~/qnx-qemu
[ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519
mkqnximage --type=qemu --arch=x86_64 --ssh-ident="$HOME/.ssh/id_ed25519.pub" --build
```

Launch QEMU in **Terminal 1**:
```bash
cd /path/to/qnx
./scripts/run_qemu_qnx.sh ~/qnx-qemu
```

Verify root SSH from **Terminal 2**:
```bash
ssh -p 2222 root@127.0.0.1 uname -a
```

---

## 4. Deploy & Run Verification Sweeps (Terminal 2)

```bash
cd /path/to/qnx
source ~/qnx800/qnxsdp-env.sh

# Option A: Fast LZ4 crash-isolation demo + on-target CRC32 verify + AI post-mortem
FLIGHTREC_COMPRESSION=lz4 ./scripts/deploy_and_demo_qnx.sh

# Option B: Full verification sweep (qnx-ports recipe install, upstream Catch2 tests,
#           live ASan-killed ai_planner_asan -> /dev/flightrec, LZ4 demo, optional aarch64le QEMU)
./scripts/verify_qnx_phase4.sh
```

What `deploy_and_demo_qnx.sh` executes on QNX 8.0 QEMU:
1. Copies the 7 core QNX 8.0 `x86_64` binaries (`mcap_qnx_tests`, `qnx_mcap_info`, `flightrec_daemon`, `flightrec_ctl`, `veh_ctrl`, `perception_sim`, `ai_planner`) into `/tmp/qnx_mcap/`.
2. Runs `uname -a` and `/tmp/qnx_mcap/mcap_qnx_tests` (8/8 tests + None/LZ4/Zstd benchmarks).
3. Starts `/dev/flightrec` (`flightrec_daemon --compression lz4 --posttrigger-ms 1800`), `veh_ctrl`, `perception_sim`, and `ai_planner --fault-mode sequence`.
4. `ai_planner` cruises nominally → emits rogue `42.5 m/s` (`veh_ctrl` clamps to `14.0 m/s`, snapshot #1 sealed) → raises real `SIGSEGV` (`_PULSE_CODE_DISCONNECT` fires `close_ocb`, snapshot #2 sealed) → `veh_ctrl` smoothly brakes to `0.0 m/s` (`SAFE_STOP_FALLBACK`, snapshot #3 sealed).
5. Prints live `cat /dev/flightrec` JSON and `flightrec_ctl status`, then runs `qnx_mcap_info --verify-crc` natively on QNX 8.0.
6. Pulls `.mcap` recordings into `recordings/qnx8-run/` and runs `host/ai_postmortem.py` → `report.json` and `report.md`.

---

## 5. Visualize in Foxglove Studio / Lichtblick & Mission Control Dashboard

```bash
python3 host/foxglove_bridge.py \
  --replay "$(ls -t recordings/qnx8-run/flightrec_live_*.mcap | head -n 1)" \
  --report-json recordings/qnx8-run/report.json
```

- **Foxglove Studio / Lichtblick:** *Layouts → Import from file* → `host/foxglove_studio_layout.json` → *Open Connection → Foxglove WebSocket* → `ws://127.0.0.1:8765` (or drag-and-drop `recordings/qnx8-run/flightrec_live_*.mcap`).
- **Mission Control Dashboard:** Open `http://127.0.0.1:8080` in your browser and press **Play Replay**.

---

## 6. Pre-Submission Checklist

1. Verify `https://github.com/cosmoh8sgrass/flightrec` is set to **Public**, has an **About** description, and displays **Apache-2.0 license** in GitHub's sidebar.
2. Record a **public YouTube video (< 3 min, no copyrighted music)** following `docs/DEVPOST_SUBMISSION.md`.
3. Submit on `https://qnx.devpost.com/` (Category: `Open-Source Contribution & Ports`; Bonus Codelab URL: `https://github.com/cosmoh8sgrass/flightrec/blob/main/codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md`).
4. Include the two upstream pull requests in Devpost: https://github.com/qnx-ports/build-files/pull/383 (`qnx-ports/build-files`) and https://github.com/qnx/codelabs/pull/156 (`qnx/codelabs`). Their text is in `docs/UPSTREAM_PR_DRAFT.md`.
