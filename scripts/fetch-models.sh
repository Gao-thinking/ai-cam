#!/usr/bin/env bash
# 下载 YOLO11n ONNX 权重到 ./models（约 11MB）
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p models
OUT=models/yolo11n.onnx
URL="https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11n.onnx"
PROXY="${HTTPS_PROXY:-}"

if [ -s "$OUT" ] && [ "$(stat -f%z "$OUT" 2>/dev/null || stat -c%s "$OUT")" -gt 5000000 ]; then
  echo "model already present: $OUT"
  exit 0
fi

try() {
  echo "downloading: $1"
  curl -fL --retry 3 --retry-all-errors ${PROXY:+--proxy "$PROXY"} -o "$OUT" "$1"
}

try "$URL" || try "https://ghfast.top/$URL" || try "https://gh-proxy.com/$URL"
echo "ok: $(ls -lh "$OUT" | awk '{print $5}')"
