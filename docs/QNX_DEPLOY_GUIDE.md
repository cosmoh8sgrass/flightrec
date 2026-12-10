# QNX SDP 8.0 Build, QEMU Deployment & Demo Guide

Step-by-step guide to build `qnx-mcap` + `/dev/flightrec` natively for **QNX OS 8.0**, run the multi-process crash-isolation demo inside **QEMU** (x86\_64) on Ubuntu Linux or Windows 11 WSL2, inspect recordings in **Foxglove Studio**, and record the hackathon demo video.

---

## 1. Prerequisites (~15 minutes, one-time)

1. **Get a free QNX Everywhere Non-Commercial SDP 8.0 license:**
   - Sign in / register at [qnx.com/products/everywhere](https://www.qnx.com/products/everywhere/).
   - Download **QNX Software Center (Linux)** and install **QNX Software Development Platform (SDP) 8.0** into `~/qnx800` (requires ~8–12 GB free disk space).
   - Also install **QNX OS 8.0 x86\_64 Quick Start Target Image (QSTI)** (or use `mkqnximage` included with SDP 8.0).
2. **Install host packages (Ubuntu / WSL2 Ubuntu):**
   ```bash
   sudo apt update
   sudo apt install -y git cmake make build-essential python3 qemu-system-x86 qemu-kvm openssh-client
   ```
   *(Optional: enable KVM without sudo via `sudo usermod -aG kvm $USER` and reopen your shell.)*
3. **Install Foxglove Studio (optional, recommended for the 3D demo):**
   - Download free desktop app from [foxglove.dev/download](https://foxglove.dev/download) or open [app.foxglove.dev](https://app.foxglove.dev).

---

## 2. Clone & Cross-Compile for QNX 8.0

```bash
git clone https://github.com/cosmoh8sgrass/qnx.git
cd qnx

# Activate QNX SDP 8.0 toolchain (qcc, q++, mkqnximage, secpolcompile)
source ~/qnx800/qnxsdp-env.sh

# Sanity-check compiler
q++ --version

# Fetch pinned upstream foxglove/mcap, apply QNX 8.0 patch, and cross-compile for x86_64
./scripts/build_qnx.sh x86_64
```

Expected outputs in `build-qnx-x86_64/`:
- `mcap_qnx_tests` — MCAP port validation & throughput benchmark binary
- `flightrec_daemon` — Native QNX 8.0 `/dev/flightrec` Resource Manager
- `flightrec_ctl` — `devctl()` CLI control utility
- `veh_ctrl`, `perception_sim`, `ai_planner` — Simulated robotics/AV stack
- `secpol.bin` — Compiled QNX 8.0 least-privilege security policy (if `secpolcompile` is in PATH)

*(Optional: build ARM64 binaries for Raspberry Pi 5 with `./scripts/build_qnx.sh aarch64le`, or test the full official `qnx-ports` Make flow with `make -C ports/mcap install USE_INSTALL_ROOT=true INSTALL_ROOT_nto=/tmp/qnx-stage JLEVEL=$(nproc)`.)*

---

## 3. Boot QNX 8.0 in QEMU

### Option A — Generate a fresh QEMU image with `mkqnximage`
```bash
source ~/qnx800/qnxsdp-env.sh
mkdir -p ~/qnx-qemu && cd ~/qnx-qemu
# Root SSH login needs a key baked into the image (deploy_and_demo_qnx.sh uses it)
[ -f ~/.ssh/id_ed25519.pub ] || ssh-keygen -q -t ed25519 -N "" -f ~/.ssh/id_ed25519
mkqnximage --type=qemu --arch=x86_64 --ssh-ident=$HOME/.ssh/id_ed25519.pub --build
```

### Option B — Use the downloaded QNX 8.0 x86\_64 QSTI directory
Point `./scripts/run_qemu_qnx.sh` at the folder containing `output/disk-qemu.vmdk` and `output/ifs.bin`.

### Launch QEMU (Terminal 1)
```bash
cd /path/to/qnx
./scripts/run_qemu_qnx.sh ~/qnx-qemu
```
> **8 GB RAM laptop tip:** Edit `-m 4G` to `-m 2G` and `-smp 4` to `-smp 2` in `scripts/run_qemu_qnx.sh` if needed.

Wait until the QNX shell login prompt appears (default `root` / `root`). Verify SSH from Terminal 2:
```bash
ssh -p 2222 root@127.0.0.1 uname -a
```

---

## 4. Deploy & Run the Live Crash-Isolation Demo (Terminal 2)

```bash
cd /path/to/qnx
./scripts/deploy_and_demo_qnx.sh
```

What this automatically executes on QNX 8.0 QEMU:
1. Copies all 6 QNX 8.0 `x86_64` binaries into `/tmp/qnx_mcap/`.
2. Runs `uname -a` and `/tmp/qnx_mcap/mcap_qnx_tests` natively on QNX 8.0 (4/4 tests + throughput benchmark).
3. Starts `/dev/flightrec` (`flightrec_daemon`), `veh_ctrl`, `perception_sim`, and `ai_planner --fault-mode sequence`.
4. `ai_planner` cruises nominally → sends a rogue `42.5 m/s` command (`veh_ctrl` clamps to `14.0 m/s`, snapshot #1 sealed) → terminates abruptly (`_exit(139)` → QNX `_PULSE_CODE_DISCONNECT` fires `close_ocb` → snapshot #2 sealed) → `veh_ctrl` brakes to `0.0 m/s` (`SAFE_STOP_FALLBACK`, snapshot #3 sealed).
5. Prints live `cat /dev/flightrec` JSON and `flightrec_ctl status`.
6. Pulls the QNX-generated `.mcap` files into `recordings/qnx8-run/` and runs `host/ai_postmortem.py` → outputs `report.json` and `report.md`.

---

## 5. Visualize in Foxglove Studio 3D & Mission Control Dashboard

```bash
# Replay QNX-generated .mcap into Foxglove Studio (ws://127.0.0.1:8765)
# AND serve the Mission Control dashboard (http://127.0.0.1:8080):
python3 host/foxglove_bridge.py \
  --replay "$(ls -t recordings/qnx8-run/flightrec_live_*.mcap | head -n 1)" \
  --report-json recordings/qnx8-run/report.json
```

- **Foxglove Studio:** Open Connection → **Foxglove WebSocket** → `ws://127.0.0.1:8765` (or simply drag-and-drop `recordings/qnx8-run/flightrec_live_*.mcap` into Foxglove Studio!). Add a **3D** panel (set fixed frame `map`), a **Plot** panel (`/vehicle/telemetry.ai_cmd_speed_mps` & `/vehicle/telemetry.speed_mps`), and a **Log** panel (`/flightrec/logs`).
- **Mission Control Dashboard:** Open `http://127.0.0.1:8080` in your browser and press **Play Replay**.

---

## 6. Final Submission Checklist (Before Dec 15, 2026, 2:00 PM EST)

1. Update the **Verification Status** table in `README.md` with your actual QNX 8.0 `uname -a`, `mcap_qnx_tests` throughput output, and `secpolcompile` result, then commit & push!
2. Record a **public YouTube video (< 3 min, no copyrighted music)** following the timestamped script in `docs/DEVPOST_SUBMISSION.md`.
3. Verify GitHub's **About** sidebar detects `Apache-2.0 license` (already provided via `LICENSE`).
4. Submit on `https://qnx.devpost.com/`:
   - **Category:** `Open-Source Contribution & Ports`
   - **Bonus:** `Best Codelab or Tutorial` — link directly to `https://github.com/cosmoh8sgrass/qnx/blob/main/codelab/qnx8-asan-mcap-flightrec/qnx8-asan-mcap-flightrec.md`
   - **Description:** Paste from `docs/DEVPOST_SUBMISSION.md` (with your live QNX 8.0 output pasted in).
   - *(Optional extra polish)* Open the upstream PRs drafted in `docs/UPSTREAM_PR_DRAFT.md` and link them in Devpost.
