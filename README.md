# AI Cam — 本地 AI 监控摄像头识别 + 自动动作

借鉴小米 [xiaomi-miloco](https://github.com/XiaoMi/xiaomi-miloco) 的分层思想（摄像头作为感知入口 → 本地模型理解 → 事件引擎 → 规则/任务 → 动作执行），但**不依赖米家账号、不依赖云端大模型、厂商中立（RTSP）**，整套服务用 `docker compose` 跑在本机。

```
RTSP 摄像头/测试流
   ↓ mediamtx（统一流入口）
帧采样（2 FPS，单路只解码一次）
   ↓
YOLO11n (ONNX, CPU) ──→ IoU 跟踪 ──→ 区域判定 ──→ 状态机（进入/停留/离开）
   ↓                                                    ↓
（可选）本地 VLM 复核 ────────────────────────────→ 事件落库 + MQTT 发布
                                                          ↓
                                                    规则引擎（条件/冷却/幂等）
                                                          ↓
                                            动作：MQTT 控设备 / Webhook 报警
```

## 服务清单

| 服务 | 作用 | 端口 | 资源（实测约占） |
|---|---|---|---|
| `mediamtx` | RTSP 流入口/代理 | 8554, 8889 | ~20 MB |
| `mosquitto` | MQTT 事件总线/动作通道 | 1883 | ~10 MB |
| `vision` | 检测 + 跟踪 + 事件 + 规则 + 动作 + REST API | 8080 | ~171 MB（实测） |
| `sim-camera` | 测试用合成摄像头（人物照片循环推流） | - | ~50 MB |
| `webhook-sink` | 动作接收端（模拟 HA / 告警平台） | 9000 | ~20 MB |

## 快速开始（Apple Silicon Mac）

```bash
# 1) Docker 运行时：Lima(vz) + 国内镜像加速（没装 docker 时自动 brew 安装）
bash scripts/start-mac.sh
export DOCKER_HOST=unix://$HOME/.lima/aicam/sock/docker.sock

# 2) 模型权重（约 11MB，GitHub 不通时自动走镜像）
bash scripts/fetch-models.sh

# 3) 起服务
docker compose up -d --build

# 4) 看结果
curl -s localhost:8080/api/v1/health | python3 -m json.tool
curl -s "localhost:8080/api/v1/events?limit=5" | python3 -m json.tool
curl -s localhost:9000/actions | python3 -m json.tool     # 动作真的被执行了吗
```

测试流由 `sim-camera` 生成：人物出现 20 秒 → 黑屏 8 秒 → 再出现，循环推送到 `rtsp://mediamtx:8554/front_door`，因此会稳定产生 `person_entered / person_stayed / person_exited` 事件。

## Web 界面

浏览器打开 **http://localhost:8080/** 就是 dashboard：顶部摄像头状态与未确认数，左侧「提示」列表（带截图、可逐条确认/一键全部确认），右侧摄像头与规则，底部最近事件时间线，每 3 秒自动刷新。

当前是**提示模式**：规则命中只生成提示（落库 + Web UI 展示 + MQTT `aicam/alert/{camera}/created`），不会自动控制设备。要恢复设备动作：规则里取消 `actions` 注释，并设 `ACTIONS_ENABLED=true`。

摄像头预览：每张摄像头卡片有「预览」按钮，**默认关闭**。点开即用 MJPEG 显示带检测框的实时画面（复用已解码帧，不额外占摄像头连接，约 10fps / 960px）；关闭时，若该摄像头本身是停用状态，会顺带停掉它的 worker，启用中的主摄像头不受影响。

接口补充：`/api/v1/alerts`、`/api/v1/alerts/{id}/ack`、`/api/v1/alerts/ack-all`、`/api/v1/ui/summary`、`POST /api/v1/cameras/{id}/start|stop`、`GET /api/v1/cameras/{id}/snapshot.jpg|stream.mjpg`，另有 Swagger 文档 `/docs`。

## 接真实摄像头

改 `config/cameras.yaml`：

```yaml
- id: front_door
  enabled: true
  rtsp:
    url: rtsp://user:pass@192.168.1.50:554/stream1
    transport: tcp
```

然后 `docker compose restart vision` 即可。测试流 `sim-camera` 已放在 `demo` profile 里，默认不启动；
需要重新演示合成流时用：

```bash
docker compose --profile demo up -d sim-camera
```

摄像头建议：优先用**子码流**做 AI 检测（720p 足够），主码流留给录像；RTSP 走 TCP 更稳。

注意：不少家用摄像头**只允许 1 路 RTSP 连接**，所以 vision 占用时，VLC/ffprobe 再拉同一路会失败；要单独排查先 `docker compose stop vision`。

开机自启：`limactl start aicam`（或 `brew services start lima`）+ `docker compose up -d`。

## 规则与动作

`config/rules.yaml` 里每条规则 = 触发事件 + 条件 + 冷却 + 动作：

```yaml
- rule_id: entrance_person_light
  trigger: {event_types: [person_entered], camera_ids: [front_door], zones: [entrance]}
  conditions:
    all:
      - {field: event.object.confidence, operator: gte, value: 0.5}
      - {field: time.hour, operator: between, value: [22, 6]}   # 支持跨午夜
  debounce: {cooldown_seconds: 60, max_triggers_per_hour: 20}
  actions:
    - {type: mqtt.publish, topic: home/lights/entrance/set, payload: {state: "ON"}}
    - {type: webhook.post, url: "http://webhook-sink:9000/actions", body: {event_id: "${event_id}"}}
```

- 动作类型白名单：`mqtt.publish` / `webhook.post`；未知类型会被标记 `blocked`，不会执行。
- 每个动作有幂等键（`event_id:rule_id:index:type`），MQTT 重投不会重复开灯。
- 高风险动作（开锁、解除报警）不应只依赖视觉判断，建议只发 `webhook.post` 到人工确认流程。

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/health` | 摄像头状态、MQTT 连接、事件统计 |
| GET | `/api/v1/cameras` | 摄像头/区域/运行状态 |
| GET | `/api/v1/events?limit=50&camera=&event_type=` | 事件列表 |
| GET | `/api/v1/events/{id}` | 单事件详情 |
| GET | `/api/v1/rules` | 已加载规则 |
| GET | `/api/v1/actions?limit=50` | 动作审计（ok/failed/blocked） |
| GET | `/api/v1/stats` | 事件计数 |

MQTT topic：

```
aicam/event/{camera_id}/created      # 事件（QoS1）
aicam/camera/{camera_id}/status      # 在线状态
aicam/action/{name}/request|result   # 自定义动作通道
```

## 可选：本地 VLM 复核

在 macOS 原生跑 Ollama（容器内拿不到 Metal 加速）：

```bash
brew install ollama && brew services start ollama
launchctl setenv OLLAMA_HOST 0.0.0.0          # 让 Lima 容器能访问 Mac 上的 Ollama
brew services restart ollama
ollama pull gemma3:4b
```

把 `config/cameras.yaml` 里目标的 `vlm.enabled` 改成 `true`，容器通过 `host.lima.internal:11434` 调用。

> 注：`qwen2.5vl:3b` 在 Ollama 0.40.x 上因 `qwen25vl` 架构兼容问题无法加载，已切换为 `gemma3:4b`（实测 12s/帧，输出稳定 JSON）。VLM 挂了只会 `vlm_status: unavailable` 并降级为纯 YOLO 事件，不影响监控主链路。

## 常用运维

```bash
docker compose logs -f vision              # 事件/规则/动作日志
docker compose ps                          # 健康状态
docker compose down                        # 停止
sqlite3 data/aicam.db 'select event_type,count(*) from events group by 1;'
open http://localhost:8080/snapshots/      # 事件截图目录
```

数据都在 `./data`：`aicam.db`（事件/动作审计）、`snapshots/`（事件截图，按日期分层）、`sink/actions.jsonl`（动作接收记录）。

## 国内加速（Docker / pip / git / 模型）

- `docker-compose.yml` 默认使用 `python:3.12` 完整镜像，vision/sim-camera 安装时优先走清华 pip 源（`https://pypi.tuna.tsinghua.edu.cn/simple`），避免 alpine 缺 `git`/`apt-get`。
- Unraid 运行时 compose 从 GitHub 克隆时，自动依次尝试 `https://ghfast.top`、`https://mirror.ghproxy.com`、`https://gh-proxy.com`、源站，并使用 `--depth 1` shallow clone。
- `scripts/fetch-models.sh` 同样支持 `MODEL_MIRROR` 环境变量与断点续传（`curl -C -`），默认优先国内 GitHub 镜像。
- Docker daemon 可额外配置镜像加速，例如在 `/etc/docker/daemon.json` 中写入：

```json
{
  "registry-mirrors": [
    "https://docker.m.daocloud.io",
    "https://hub-mirror.c.163.com",
    "https://mirror.baidubce.com"
  ]
}
```

  修改后执行 `systemctl restart docker`（或 Unraid 重启 Docker）。
- Unraid 部署时 vision 主机端口为 **28080**（18080 被 shinobipro 占用），访问地址为 `http://192.168.50.223:28080/`。

## 已知限制

- CPU 推理：M1 上 YOLO11n 640×640 单帧约 100–300 ms，采样 1–2 FPS 足够，不建议对多路做高 FPS。
- 跟踪是轻量 IoU 跟踪，遮挡后 ID 会切换；事件去重靠状态机 + 规则冷却兜底。
- 测试流是静态照片缩放，"检测"结果稳定但不含真实运动模糊/光照变化。
- `xiaomi-miloco` 仅限非商业使用；本项目独立实现，只借鉴其分层架构，不含其代码。
