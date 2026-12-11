#!/usr/bin/env bash
# Builds a static Mission Control replay of one /dev/flightrec recording: the dashboard,
# the post-mortem report.json it loads, and the .mcap itself for Foxglove or Lichtblick.
# No server or bridge is needed; any static host (GitHub Pages, Cloudflare Pages) serves it.
#
#   ./scripts/build_replay_site.sh samples/qnx8-asan/flightrec_live_<n>.mcap [out_dir]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MCAP="${1:?usage: build_replay_site.sh <recording.mcap> [out_dir]}"
OUT="${2:-${REPO_ROOT}/build-site}"

[ -f "${MCAP}" ] || { echo "[build_replay_site] ERROR: ${MCAP} not found" >&2; exit 1; }
MCAP_ABS="$(cd "$(dirname "${MCAP}")" && pwd)/$(basename "${MCAP}")"

rm -rf "${OUT}"
mkdir -p "${OUT}"
python3 "${REPO_ROOT}/host/ai_postmortem.py" "${MCAP_ABS}" --no-llm --strict \
  --json-out "${OUT}/report.json" --md-out "${OUT}/report.md" > /dev/null
cp "${REPO_ROOT}/host/dashboard/index.html" "${OUT}/index.html"
cp "${MCAP_ABS}" "${OUT}/recording.mcap"
cp "${REPO_ROOT}/host/foxglove_studio_layout.json" "${OUT}/foxglove_layout.json"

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

echo "[build_replay_site] ${OUT}: index.html, report.json, report.md, recording.mcap, foxglove_layout.json"
