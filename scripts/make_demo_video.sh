#!/usr/bin/env bash
# Joins the recorded demo shots into one Devpost-ready video: the title card, every shot
# in file-name order, then the end card, all at 1920x1080 / 30 fps with stereo audio.
# Fails if the result is 3:00 or longer, Devpost's limit for the demo video.
#
#   ./scripts/make_demo_video.sh <shots_dir> [out.mp4]
#
# <shots_dir> holds the screen recordings, played in name order (01_port.mp4, 02_drive.mkv, ...).
# Shots without sound get silence, so a voice-over can be on some shots only.
# Optional <shots_dir>/captions.srt is burned in (timed against the finished video).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SHOTS="${1:?usage: make_demo_video.sh <shots_dir> [out.mp4]}"
OUT="${2:-${REPO_ROOT}/demo_video.mp4}"
TITLE_CARD="${TITLE_CARD:-${REPO_ROOT}/docs/media/gallery-1-title.png}"
END_CARD="${END_CARD:-${REPO_ROOT}/docs/media/video-end.png}"
TITLE_SECONDS="${TITLE_SECONDS:-4}"
END_SECONDS="${END_SECONDS:-5}"
LIMIT_SECONDS=180

for tool in ffmpeg ffprobe; do
  command -v "${tool}" > /dev/null || { echo "[make_demo_video] ERROR: ${tool} not found (apt install ffmpeg)" >&2; exit 1; }
done
[ -d "${SHOTS}" ] || { echo "[make_demo_video] ERROR: ${SHOTS} is not a directory" >&2; exit 1; }

mapfile -t CLIPS < <(find "${SHOTS}" -maxdepth 1 -type f \
  \( -iname '*.mp4' -o -iname '*.mkv' -o -iname '*.mov' -o -iname '*.webm' \) | LC_ALL=C sort)
[ "${#CLIPS[@]}" -gt 0 ] || { echo "[make_demo_video] ERROR: no .mp4/.mkv/.mov/.webm shots in ${SHOTS}" >&2; exit 1; }

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT

# Same size, frame rate, pixel format and audio layout everywhere, so the parts can be
# joined without re-encoding them a second time.
VF="scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=0x0b0f17,fps=30,format=yuv420p,setsar=1"
ENC=(-c:v libx264 -preset veryfast -crf 20 -c:a aac -b:a 160k -ar 48000 -ac 2 -movflags +faststart)

n=0
card() {  # card <png> <seconds>
  n=$((n + 1))
  ffmpeg -nostdin -loglevel error -y -loop 1 -framerate 30 -t "$2" -i "$1" \
    -f lavfi -t "$2" -i anullsrc=r=48000:cl=stereo \
    -vf "${VF}" -shortest "${ENC[@]}" "${WORK}/part_$(printf %03d "${n}").mp4"
}
shot() {  # shot <clip>
  n=$((n + 1))
  local out
  out="${WORK}/part_$(printf %03d "${n}").mp4"
  if [ -n "$(ffprobe -v error -select_streams a -show_entries stream=index -of csv=p=0 "$1")" ]; then
    ffmpeg -nostdin -loglevel error -y -i "$1" -vf "${VF}" "${ENC[@]}" "${out}"
  else
    ffmpeg -nostdin -loglevel error -y -i "$1" -f lavfi -i anullsrc=r=48000:cl=stereo \
      -vf "${VF}" -shortest "${ENC[@]}" "${out}"
  fi
}

[ -f "${TITLE_CARD}" ] && card "${TITLE_CARD}" "${TITLE_SECONDS}"
for c in "${CLIPS[@]}"; do
  echo "[make_demo_video] + $(basename "${c}")"
  shot "${c}"
done
[ -f "${END_CARD}" ] && card "${END_CARD}" "${END_SECONDS}"

# Names relative to parts.txt, which the concat demuxer resolves against the list's folder.
for p in "${WORK}"/part_*.mp4; do printf "file '%s'\n" "$(basename "${p}")"; done > "${WORK}/parts.txt"
ffmpeg -nostdin -loglevel error -y -f concat -i "${WORK}/parts.txt" -c copy "${WORK}/joined.mp4"

if [ -f "${SHOTS}/captions.srt" ]; then
  cp "${SHOTS}/captions.srt" "${WORK}/captions.srt"
  # Run from WORK so the subtitles filter gets a path with no drive letter or spaces to escape.
  (cd "${WORK}" && ffmpeg -nostdin -loglevel error -y -i joined.mp4 \
    -vf "subtitles=captions.srt:force_style='FontSize=22,Outline=2'" -c:a copy \
    -c:v libx264 -preset veryfast -crf 20 -movflags +faststart final.mp4)
else
  mv "${WORK}/joined.mp4" "${WORK}/final.mp4"
fi

DURATION="$(ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 "${WORK}/final.mp4")"
mv "${WORK}/final.mp4" "${OUT}"
echo "[make_demo_video] ${OUT}: ${DURATION} s"
if awk -v d="${DURATION}" -v l="${LIMIT_SECONDS}" 'BEGIN { exit !(d >= l) }'; then
  echo "[make_demo_video] ERROR: the video is ${DURATION} s; Devpost needs it under ${LIMIT_SECONDS} s. Trim a shot." >&2
  exit 1
fi
