#!/usr/bin/env bash
# macOS(Apple Silicon) 一键准备 Docker 运行时：Lima(vz) + Docker + 国内镜像加速
# 用法: bash scripts/start-mac.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VM_NAME="${VM_NAME:-aicam}"
IMAGE="$HOME/.cache/ai-cam/ubuntu-noble-arm64.img"
IMAGE_URL="https://mirrors.tuna.tsinghua.edu.cn/ubuntu-cloud-images/noble/current/noble-server-cloudimg-arm64.img"

command -v limactl >/dev/null 2>&1 || brew install lima docker docker-compose

mkdir -p "$(dirname "$IMAGE")"
if [ ! -s "$IMAGE" ]; then
  echo "==> downloading Ubuntu cloud image (tsinghua mirror)"
  curl -fL --retry 3 -o "$IMAGE" "$IMAGE_URL"
fi

if ! limactl list --format '{{.Name}} {{.Status}}' 2>/dev/null | grep -q "^$VM_NAME Running"; then
  echo "==> starting lima VM: $VM_NAME (6 CPU / 8 GiB / 60 GiB)"
  sed "s|/Users/gaothinkin/Coding/ai-cam|$ROOT|" "$ROOT/infra/lima-aicam.yaml" > /tmp/aicam.lima.yaml
  limactl start --name "$VM_NAME" --tty=false /tmp/aicam.lima.yaml
fi

# docker compose 插件（brew 安装的 compose 不在默认插件目录）
python3 - "$HOME/.docker/config.json" <<'PY'
import json, os, sys
path = sys.argv[1]
os.makedirs(os.path.dirname(path), exist_ok=True)
cfg = {}
if os.path.exists(path):
    try:
        cfg = json.load(open(path))
    except Exception:
        cfg = {}
dirs = cfg.setdefault("cliPluginsExtraDirs", [])
plugin_dir = "/opt/homebrew/lib/docker/cli-plugins"
if plugin_dir not in dirs:
    dirs.append(plugin_dir)
json.dump(cfg, open(path, "w"), indent=2)
PY

export DOCKER_HOST="unix://$HOME/.lima/$VM_NAME/sock/docker.sock"
echo "export DOCKER_HOST=$DOCKER_HOST"
docker info --format 'server={{.ServerVersion}} arch={{.Architecture}} mirrors={{json .RegistryConfig.Mirrors}}'
docker compose version
