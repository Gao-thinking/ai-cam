#!/bin/bash
set -euo pipefail

ASSETS=/assets
WORK=/tmp/work
mkdir -p "$WORK"

wait_rtsp() {
  for _ in $(seq 1 60); do
    if (echo > /dev/tcp/mediamtx/8554) 2>/dev/null; then
      return 0
    fi
    sleep 1
  done
  echo "mediamtx:8554 not reachable"
  return 1
}

# 用一张人物照 + 黑屏交替，模拟“有人出现 → 离开 → 再出现”的真实事件节奏
if [ ! -f "$WORK/sample.mp4" ]; then
  echo "building sample stream..."
  ffmpeg -hide_banner -loglevel error -y -loop 1 -i "$ASSETS/person.jpg" \
    -vf "scale=1280:-2,zoompan=z='min(zoom+0.0006,1.12)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=250:s=1280x720:fps=12" \
    -t 20 -c:v libx264 -preset veryfast -pix_fmt yuv420p "$WORK/person.mp4"

  ffmpeg -hide_banner -loglevel error -y -f lavfi -i "color=c=black:s=1280x720:r=12" \
    -t 8 -c:v libx264 -preset veryfast -pix_fmt yuv420p "$WORK/black.mp4"

  printf "file '%s/person.mp4'\nfile '%s/black.mp4'\nfile '%s/person.mp4'\nfile '%s/black.mp4'\n" \
    "$WORK" "$WORK" "$WORK" "$WORK" > "$WORK/list.txt"
  ffmpeg -hide_banner -loglevel error -y -f concat -safe 0 -i "$WORK/list.txt" -c copy "$WORK/sample.mp4"
fi

wait_rtsp || exit 1
echo "publishing rtsp://mediamtx:8554/front_door"

while true; do
  ffmpeg -hide_banner -loglevel warning -re -stream_loop -1 -i "$WORK/sample.mp4" \
    -c:v libx264 -preset veryfast -tune zerolatency -g 24 -pix_fmt yuv420p \
    -f rtsp -rtsp_transport tcp rtsp://mediamtx:8554/front_door || true
  echo "publisher stopped, retrying in 3s"
  sleep 3
done
