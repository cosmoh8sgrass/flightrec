#!/usr/bin/env bash
# Builds a static Mission Control replay of one /dev/flightrec recording: the dashboard,
# the post-mortem report.json it loads, and the .mcap itself for Foxglove or Lichtblick.
# No server or bridge is needed; any static host (GitHub Pages, Cloudflare Pages) serves it.
#
#   ./scripts/build_replay_site.sh samples/qnx8-asan/flightrec_live_<n>.mcap [out_dir]
#
# BINARY_DIR=build-qnx-x86_64   resolve QNX's module+offset ASan frames with ntox86_64-addr2line,
#                               so the page shows the faulting source line (needs the QNX SDP).
# REPORT_DIR=samples/qnx8-asan  reuse report.json/report.md from an earlier BINARY_DIR build
#                               instead of re-running the post-mortem (CI has no QNX SDP).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MCAP="${1:?usage: build_replay_site.sh <recording.mcap> [out_dir]}"
OUT="${2:-${REPO_ROOT}/build-site}"

[ -f "${MCAP}" ] || { echo "[build_replay_site] ERROR: ${MCAP} not found" >&2; exit 1; }
MCAP_ABS="$(cd "$(dirname "${MCAP}")" && pwd)/$(basename "${MCAP}")"

rm -rf "${OUT}"
mkdir -p "${OUT}"
if [ -n "${REPORT_DIR:-}" ]; then
  for f in report.json report.md; do
    [ -f "${REPORT_DIR}/${f}" ] || { echo "[build_replay_site] ERROR: ${REPORT_DIR}/${f} not found" >&2; exit 1; }
    cp "${REPORT_DIR}/${f}" "${OUT}/${f}"
  done
  # A report from another recording would describe a crash this page doesn't replay.
  python3 - "${OUT}/report.json" "$(basename "${MCAP}")" <<'EOF'
import json, sys
name = json.load(open(sys.argv[1], encoding="utf-8")).get("mcap_file")
if name != sys.argv[2]:
    sys.exit(f"[build_replay_site] ERROR: the saved report is for {name}, not {sys.argv[2]}")
EOF
else
  SYM_ARGS=()
  [ -n "${BINARY_DIR:-}" ] && SYM_ARGS=(--binary-dir "${BINARY_DIR}")
  python3 "${REPO_ROOT}/host/ai_postmortem.py" "${MCAP_ABS}" --no-llm --strict "${SYM_ARGS[@]}" \
    --json-out "${OUT}/report.json" --md-out "${OUT}/report.md" > /dev/null
fi
cp "${REPO_ROOT}/host/dashboard/index.html" "${OUT}/index.html"
mkdir -p "${OUT}/fonts"
cp "${REPO_ROOT}/host/dashboard/fonts/"* "${OUT}/fonts/"
cp "${MCAP_ABS}" "${OUT}/recording.mcap"
cp "${REPO_ROOT}/host/foxglove_studio_layout.json" "${OUT}/foxglove_layout.json"
# The dashboard asks for config.json to find the bridge; without ws_port it switches the
# live controls off. Shipping the file keeps a 404 out of every visitor's console.
echo '{"static_replay": true}' > "${OUT}/config.json"

# The report quotes the paths it was built from; a public page should not carry the
# builder's home directory or checkout location.
python3 - "${OUT}/report.json" "${OUT}/report.md" "${REPO_ROOT}" "${HOME}" "$(basename "${MCAP}")" <<'EOF'
import json, sys
from pathlib import Path

report_json, report_md, repo, home, name = sys.argv[1:6]
replacements = [(repo, "<repo>"), (home, "~")]

def scrub(value):
    if isinstance(value, str):
        for old, new in replacements:
            if old and old != "/":
                value = value.replace(old, new)
        return value
    if isinstance(value, list):
        return [scrub(v) for v in value]
    if isinstance(value, dict):
        return {k: scrub(v) for k, v in value.items()}
    return value

report = scrub(json.loads(Path(report_json).read_text(encoding="utf-8")))
report["mcap_file"] = name
Path(report_json).write_text(json.dumps(report, indent=2), encoding="utf-8")
md = Path(report_md).read_text(encoding="utf-8")
Path(report_md).write_text(scrub(md), encoding="utf-8")
EOF

echo "[build_replay_site] ${OUT}: index.html, fonts/, report.json, report.md, recording.mcap, foxglove_layout.json, config.json"
