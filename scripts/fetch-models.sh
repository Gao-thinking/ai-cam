#!/usr/bin/env bash
# 下载 YOLO11n ONNX 权重到 ./models（约 10MB）
# 默认优先走国内 GitHub 镜像，失败时依次回退到其他镜像/源站。
set -euo pipefail

cd "$(dirname "$0")/.."
mkdir -p models
OUT=models/yolo11n.onnx
URL="https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx"

# 允许用户自行指定镜像前缀，例如:
# MODEL_MIRROR=https://ghfast.top bash scripts/fetch-models.sh
MIRRORS=()
if [ -n "${MODEL_MIRROR:-}" ]; then
  MIRRORS+=("${MODEL_MIRROR%/}/https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx")
fi
MIRRORS+=(
  "https://ghfast.top/https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx"
  "https://mirror.ghproxy.com/https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx"
  "https://gh-proxy.com/https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx"
  "$URL"
)

if [ -s "$OUT" ]; then
  size=$(wc -c < "$OUT")
  if [ "$size" -gt 5000000 ]; then
    echo "model already present: $OUT (${size} bytes)"
    exit 0
  fi
  echo "found incomplete model (${size} bytes), resuming download"
fi

download() {
  local url="$1"
  echo "downloading: $url"
  curl -fL --retry 5 --retry-all-errors --retry-delay 2 \
    --connect-timeout 15 --max-time 300 -C - -o "$OUT" "$url"
}

for url in "${MIRRORS[@]}"; do
  if download "$url"; then
    size=$(wc -c < "$OUT")
    if [ "$size" -gt 5000000 ]; then
      echo "ok: $(ls -lh "$OUT" | awk '{print $5}')"
      exit 0
    fi
    echo "downloaded file too small (${size} bytes), trying next mirror" >&2
  fi
done

echo "failed to download model from all mirrors" >&2
exit 1
