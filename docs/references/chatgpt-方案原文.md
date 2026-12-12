# ChatGPT 会话原文（2026-12-12，browser-harness 调用）

> 由 browser-harness 在已登录的 Chrome 中向 ChatGPT 提问并抓取，未经改写。
> 问题：基于 XiaoMi/xiaomi-miloco 设计本地 AI 监控摄像头识别 + action 方案（Docker，M1 Mac 验证）。

---

本地 AIoT 智能监控与自动动作系统技术方案

Apple Silicon 原生验证 全本地推理 厂商中立

一、总体架构与设计原则

建议设计一个独立于摄像头厂商的本地 AIoT 平台，暂定名称 LocalVision AI。

它借鉴 XiaoMi/xiaomi-miloco 的核心思想，但不直接依赖米家生态：

摄像头是全模态感知入口，负责提供 RTSP 视频流。

YOLO 是第一层实时感知，负责高频、低成本目标检测。

本地 VLM 是第二层语义理解，负责对候选事件进行场景复核。

Event Engine 将感知结果转成标准化事件。

Rule Engine 根据事件、时间、区域和状态判断是否执行动作。

Action Engine 对接 MQTT、Home Assistant、Webhook。

所有视频、模型、事件、规则和执行日志均在本地运行。

核心设计原则：

不要让 VLM 持续观看所有视频，而是让 YOLO 发现值得理解的场景，再让 VLM 进行按需推理。

这样才能在 M1、10 核 CPU、16GB 统一内存的 Mac 上获得可用的性能。

1.1 系统架构图

设备接入层

RTSP / ONVIF 摄像头 · NVR · 网络摄像头

视频感知层

Stream Manager → FFmpeg 解码 → Frame Sampler

YOLO Detection → Tracking → Dedup / Debounce

多模态理解层

VLM Gateway → Qwen2.5-VL / MiniCPM-V

候选帧复核、场景描述、目标关系、风险判断

事件与决策层

Event Bus → Event Store → Rule Engine

事件归并、状态机、时间窗口、冷却时间

自动动作层

Action Engine → MQTT / Home Assistant / Webhook

横向基础设施

PostgreSQL / SQLite · Redis 可选 · MinIO 可选 · Web UI · REST API · Prometheus · Grafana

配置、事件审计、模型管理、权限控制、健康监测。

1.2 与 miloco 思路的对应关系

miloco 类设计思想

	

LocalVision 实现




摄像头感知入口

	

RTSP/ONVIF Gateway




多模态感知

	

YOLO + 本地 VLM




场景理解

	

VLM Gateway




事件触发

	

Event Engine




规则和任务

	

Rule Engine




执行工具

	

Action Engine




OpenClaw 插件

	

可选 OpenClaw Adapter




设备生态

	

MQTT + Home Assistant

建议将 OpenClaw 放在系统最外层作为可选智能体入口，而不是放在实时视频处理主链路里。

原因是视频处理、事件判定和安全动作必须是确定性的服务，不能依赖大模型 Agent 的调用成功与否。

二、服务拆分与容器规划
2.1 推荐部署拓扑

针对 M1、10 核、16GB，建议采用：

Docker Compose 管理基础设施 + macOS 原生运行 AI 推理。

这是一个非常重要的架构决策。

Docker Desktop 在 Apple Silicon 上运行 Linux 容器，容器内通常无法直接使用 macOS 的 Metal/Core ML 加速能力。因此，不建议把 YOLO 和 VLM 都塞进普通 Linux 容器，然后假设它们可以共享 Apple GPU。

推荐将推理服务作为 macOS 原生进程运行：

YOLO：Python + ONNX Runtime/Core ML 或原生 PyTorch MPS。

VLM：Ollama 原生 macOS 服务，或者 MLX 模型服务。

其他业务服务：Docker Compose。

这样可以同时获得 Docker 部署的一致性和 Apple Silicon 的硬件加速能力。

2.2 服务清单

服务

	

运行方式

	

端口

	

主要职责




mediamtx

	

Docker

	

8554

	

RTSP 流代理、统一视频入口




api

	

Docker

	

8080

	

FastAPI、REST API、配置管理




stream-worker

	

Docker

	

内部

	

拉流、帧采样、解码调度




detector

	

macOS 原生

	

8091

	

YOLO 检测、目标跟踪




vlm

	

macOS 原生

	

11434

	

Ollama / Qwen2.5-VL




event-worker

	

Docker

	

内部

	

事件标准化、去重、状态管理




rule-engine

	

Docker

	

内部

	

规则判断、时间窗口、状态机




action-worker

	

Docker

	

内部

	

MQTT、HA、Webhook




mosquitto

	

Docker

	

1883

	

MQTT 消息代理




postgres

	

Docker

	

5432

	

事件、规则、审计存储




redis

	

Docker，可选

	

6379

	

短期队列、锁、状态缓存




dashboard

	

Docker

	

3000

	

Web 管理界面

这里的 stream-worker、event-worker、rule-engine、action-worker 可以先作为同一个 Python 服务的独立进程或模块部署，不必在第一版拆成大量微服务。

2.3 M1 内存预算

以下是规划估算，不是实测基准；实际值受模型量化、上下文长度、视频分辨率影响。

模块

	

建议内存预算




macOS + Docker Desktop

	

3.0–4.0GB




YOLO 检测服务

	

0.5–1.2GB




VLM 3B Q4

	

2.5–4.0GB




VLM 推理临时缓冲

	

0.5–1.0GB




API + Event + Rule

	

0.3–0.6GB




PostgreSQL + MQTT + Redis

	

0.3–0.7GB




视频帧缓存

	

0.3–0.8GB




系统安全余量

	

1.0–2.0GB

建议：

Docker Desktop 内存限制：3GB 左右。

YOLO：限制单模型实例。

VLM：只运行一个模型实例。

视频缓存：每路最多保留 2～4 张待处理帧。

第一阶段只启用 1～2 路摄像头。

优先使用 3B 量化模型，不要一开始运行 7B。

特别注意：统一内存是 CPU、GPU 等共享的，不是 YOLO 和 VLM 各有一份 16GB。

2.4 模型选型

YOLO：第一层感知

推荐 YOLO11n / YOLO11s，导出 ONNX，先使用 640×640 输入，按实际需要启用 Core ML 或 MPS。

检测类别：person、car、dog、cat、bicycle、package 等。

Qwen2.5-VL：优先推荐

先用 3B 版本 Q4 量化。适合场景描述、目标关系、动作语义和结构化输出。

7B 版本留作后续精度测试。

MiniCPM-V：备选

适合测试轻量化视觉理解路径。优先评估其实际 MLX/Metal 运行时支持、量化模型兼容性和输出稳定性。

推荐先建立统一接口：

Python
Run
class VLMProvider:
    async def analyze(
        self,
        images: list[bytes],
        prompt: str,
        schema: dict
    ) -> dict:
        ...

这样未来从 Ollama 切换到 MLX 或其他本地推理引擎，不需要修改事件和规则系统。

三、Docker Compose 一键部署

推荐项目目录：

Plain text
localvision/
├── docker-compose.yml
├── .env
├── config/
│   ├── cameras.yaml
│   ├── rules.yaml
│   └── models.yaml
├── app/
│   ├── api/
│   ├── stream/
│   ├── detector/
│   ├── vlm/
│   ├── events/
│   ├── rules/
│   └── actions/
├── native/
│   ├── detector/
│   └── vlm/
├── models/
├── data/
│   ├── postgres/
│   ├── snapshots/
│   ├── clips/
│   └── logs/
└── scripts/
    ├── install-mac.sh
    └── start-native-ai.sh
3.1 docker-compose.yml

下面是第一版可运行骨架。应用镜像需要在项目中提供对应 Dockerfile，业务模块按后续章节实现。

YAML

name: localvision

services:
  mediamtx:
    image: bluenviron/mediamtx:latest
    container_name: lv-mediamtx
    restart: unless-stopped
    ports:
      - "8554:8554"
      - "8888:8888"
      - "8889:8889"
    volumes:
      - ./config/mediamtx.yml:/mediamtx.yml:ro
    networks: [vision]

  mosquitto:
    image: eclipse-mosquitto:2
    container_name: lv-mqtt
    restart: unless-stopped
    ports:
      - "1883:1883"
    volumes:
      - ./config/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro
      - ./data/mqtt:/mosquitto/data
    networks: [vision]

  postgres:
    image: postgres:16-alpine
    container_name: lv-postgres
    restart: unless-stopped
    environment:
      POSTGRES_DB: localvision
      POSTGRES_USER: localvision
      POSTGRES_PASSWORD: ${DB_PASSWORD}
    ports:
      - "5432:5432"
    volumes:
      - ./data/postgres:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U localvision"]
      interval: 10s
      timeout: 5s
      retries: 5
    networks: [vision]

  redis:
    image: redis:7-alpine
    container_name: lv-redis
    restart: unless-stopped
    command: redis-server --appendonly yes
    volumes:
      - ./data/redis:/data
    networks: [vision]

  api:
    build:
      context: .
      dockerfile: Dockerfile
    container_name: lv-api
    restart: unless-stopped
    command: uvicorn app.api.main:app --host 0.0.0.0 --port 8080
    ports:
      - "8080:8080"
    environment:
      DATABASE_URL: postgresql://localvision:${DB_PASSWORD}@postgres:5432/localvision
      REDIS_URL: redis://redis:6379/0
      MQTT_HOST: mosquitto
      MQTT_PORT: 1883
      VLM_URL: http://host.docker.internal:11434
      DETECTOR_URL: http://host.docker.internal:8091
      STORAGE_PATH: /data
    volumes:
      - ./config:/app/config:ro
      - ./data:/data
    depends_on:
      postgres:
        condition: service_healthy
      mosquitto:
        condition: service_started
      redis:
        condition: service_started
    networks: [vision]

  stream-worker:
    build:
      context: .
      dockerfile: Dockerfile
    container_name: lv-stream
    restart: unless-stopped
    command: python -m app.stream.worker
    environment:
      API_URL: http://api:8080
      RTSP_PROXY: rtsp://mediamtx:8554
      DETECTOR_URL: http://host.docker.internal:8091
      REDIS_URL: redis://redis:6379/0
    depends_on: [mediamtx, redis, api]
    networks: [vision]

  event-worker:
    build:
      context: .
      dockerfile: Dockerfile
    container_name: lv-events
    restart: unless-stopped
    command: python -m app.events.worker
    environment:
      DATABASE_URL: postgresql://localvision:${DB_PASSWORD}@postgres:5432/localvision
      REDIS_URL: redis://redis:6379/0
      MQTT_HOST: mosquitto
    depends_on: [postgres, redis, mosquitto]
    networks: [vision]

  rule-worker:
    build:
      context: .
      dockerfile: Dockerfile
    container_name: lv-rules
    restart: unless-stopped
    command: python -m app.rules.worker
    environment:
      DATABASE_URL: postgresql://localvision:${DB_PASSWORD}@postgres:5432/localvision
      REDIS_URL: redis://redis:6379/0
      MQTT_HOST: mosquitto
    depends_on: [postgres, redis, mosquitto]
    networks: [vision]

  action-worker:
    build:
      context: .
      dockerfile: Dockerfile
    container_name: lv-actions
    restart: unless-stopped
    command: python -m app.actions.worker
    environment:
      DATABASE_URL: postgresql://localvision:${DB_PASSWORD}@postgres:5432/localvision
      MQTT_HOST: mosquitto
      MQTT_PORT: 1883
    depends_on: [postgres, mosquitto]
    networks: [vision]

networks:
  vision:
    driver: bridge

3.2 macOS 原生推理服务

Docker Compose 启动：

Bash
docker compose up -d --build

macOS 原生环境：

Bash
# 安装 Python 环境
brew install uv

# 安装本地模型运行环境
brew install ollama

# 下载 VLM 模型
ollama pull qwen2.5vl:3b

# 启动 Ollama
ollama serve

YOLO 原生环境：

Bash
uv venv native/.venv

source native/.venv/bin/activate

uv pip install \
  ultralytics \
  fastapi \
  uvicorn \
  pillow \
  onnxruntime

# 启动原生检测服务
python -m native.detector.server

检测服务在 8091 监听，VLM 通过 Ollama 的 11434 监听。

start-native-ai.sh 应负责启动检测服务、检查 Ollama 健康状态和检查模型是否存在。

注意：这里的 ollama pull 是模型准备步骤，不是每次启动都执行。Docker Compose 本身不会自动安装或启动 macOS 原生服务，因此要把 install-mac.sh 和 start-native-ai.sh 纳入安装脚本，才能实现完整的一键启动体验。

3.3 摄像头配置

config/cameras.yaml：

YAML
cameras:
  - id: front_door
    name: Front Door
    enabled: true

    rtsp:
      url: "rtsp://user:password@192.168.1.100:554/stream1"
      transport: tcp

    onvif:
      enabled: true
      host: "192.168.1.100"
      port: 80

    detection:
      fps: 2
      resolution: [640, 360]
      confidence: 0.45
      classes:
        - person
        - car
        - dog
        - cat

    vlm:
      enabled: true
      trigger_interval: 5
      max_images: 2

    zones:
      - id: entrance
        polygon:
          - [0.1, 0.2]
          - [0.9, 0.2]
          - [0.9, 0.95]
          - [0.1, 0.95]

生产环境不要将 RTSP 密码直接放进可提交的 YAML 文件，应该改成 Docker Secrets、环境变量或本地加密配置。

四、核心数据流设计

这一部分是整个系统最重要的部分。

4.1 完整处理链路
RTSP Camera
MediaMTX / Stream Manager
FFmpeg Decode
Frame Sampler
YOLO Detection
Object Tracking
Zone Filter
Dedup / Debounce
Candidate Event?
Snapshot / Frame Buffer
VLM Gateway
Structured JSON Validation
Confidence / Policy
Event Bus
Event Store
Rule Engine
Rule Match?
Action Queue
Action Executor
MQTT / HA / Webhook
Action Audit
No
Yes
Reject
Accept
No
Yes
4.2 各阶段具体实现

阶段

	

处理逻辑

	

推荐实现




视频解码

	

RTSP 拉流、断线重连

	

FFmpeg / PyAV




帧采样

	

只保留最新帧，避免积压

	

Latest Frame Buffer




目标检测

	

人、车、宠物、包裹

	

YOLO




跟踪

	

跨帧目标关联

	

ByteTrack




区域过滤

	

只处理指定区域

	

Polygon ROI




去重防抖

	

连续帧合并成一次事件

	

Redis/内存状态机




VLM 复核

	

生成场景描述和结构化判断

	

Qwen2.5-VL




事件管理

	

事件持久化和生命周期管理

	

PostgreSQL




规则判断

	

时间、区域、目标、事件组合

	

Python Rule Engine




自动动作

	

控灯、通知、Webhook

	

MQTT / HA

4.3 YOLO 与 VLM 的职责边界

不要让 YOLO 负责复杂语义判断，也不要让 VLM 负责精确目标计数。

举例：

摄像头拍摄到有人进入门口。

YOLO 输出：

JSON
{
  "class": "person",
  "confidence": 0.93,
  "bbox": [0.21, 0.12, 0.52, 0.91],
  "track_id": "track_001"
}

VLM 输出：

JSON
{
  "scene": "front_door",
  "description": "一名人员正在门口停留",
  "objects": ["person", "door", "package"],
  "activities": ["standing"],
  "risk": "normal",
  "is_delivery": false,
  "confidence": 0.91
}

最终事件由事件处理器结合两层结果产生，而不是直接将 VLM 文本当成事件。

4.4 事件去重与防抖

这是最容易被低估的工程问题。

假设一个人站在门口 30 秒：

YOLO 每秒检测 2 次，理论上会产生 60 次检测。

但业务上应该只产生：

person_entered

person_stayed

person_left

建议实现三层去重：

第一层：Track 去重

以 camera_id + class + track_id 为主键。

第二层：事件时间窗口去重

相同摄像头、相同区域、相同事件，在 30～60 秒窗口内合并。

第三层：事件状态机

ABSENT
CANDIDATE
PRESENT
COOLDOWN
首次检测
连续命中3次
检测消失
持续检测
连续消失5秒
冷却完成
再次出现

参数建议：

参数

	

初始值




YOLO 触发 FPS

	

2




连续命中

	

3 次




连续消失

	

5 秒




事件合并窗口

	

30 秒




VLM 冷却时间

	

10 秒




同类事件全局冷却

	

30 秒

还需要一个重要机制：event_fingerprint。

例如：

Plain text
camera_id
+ zone_id
+ event_type
+ object_class
+ track_session

生成稳定事件指纹。

注意不要只用 track_id 去重，因为跟踪器可能在遮挡后重新分配 ID。同一个人可能因此重复触发事件。

4.5 VLM 触发策略

推荐使用 Gate，而不是每帧调用 VLM。

以下情况才触发 VLM：

有新目标进入监控区域。

目标停留时间超过设定阈值。

YOLO 检测到异常目标。

多目标出现交互。

目标状态发生变化。

用户主动请求场景分析。

VLM 输入建议采用：

事件发生前 1 张关键帧。

当前帧 1 张。

可选的事件发生后 1 张。

总共最多 2～3 张图片。

对于 M1，第一版建议限制为最多 2 张。

4.6 VLM Prompt 规范

建议固定 JSON Schema，不让模型自由发挥。

Plain text
你是本地智能监控场景分析器。

根据提供的摄像头图片和检测结果判断：

1. 场景中有哪些目标？
2. 目标正在做什么？
3. 是否进入指定区域？
4. 是否存在异常情况？
5. 是否需要通知用户？

要求：
- 不推测画面中无法确认的信息。
- 不识别或推断人物身份。
- 不能确定时返回 unknown。
- 只输出符合 JSON Schema 的结果。
- 不能输出任何设备控制指令。

关键安全原则：VLM 只能提供感知结论，不能直接控制设备。

五、事件 Schema 设计

建议所有事件使用统一的 JSON 数据结构。

5.1 标准事件结构
JSON
{
  "event_id": "evt_20261212_000001",
  "event_type": "person_entered",

  "timestamp": "2026-12-12T12:30:00+08:00",

  "camera": {
    "camera_id": "front_door",
    "zone_id": "entrance"
  },

  "object": {
    "class": "person",
    "track_id": "track_001",
    "confidence": 0.93,
    "bbox": [0.21, 0.12, 0.52, 0.91]
  },

  "perception": {
    "detector": "yolo11n",
    "vlm": "qwen2.5vl:3b",
    "vlm_verified": true,
    "scene": "front_door",
    "activity": "standing",
    "risk": "normal",
    "confidence": 0.91
  },

  "evidence": {
    "snapshot": "snapshots/evt_000001.jpg",
    "clip": null
  },

  "dedup": {
    "fingerprint": "fp_abcd1234",
    "merged_count": 4
  },

  "status": "confirmed"
}
5.2 事件类型定义

Event Type

	

说明

	

触发来源




person_entered

	

人员进入

	

YOLO + Tracker




person_exited

	

人员离开

	

状态机




person_stayed

	

人员停留

	

状态机




vehicle_entered

	

车辆进入

	

YOLO




package_detected

	

包裹出现

	

YOLO + VLM




package_removed

	

包裹消失

	

Tracker + VLM




pet_detected

	

宠物出现

	

YOLO




abnormal_activity

	

异常活动

	

VLM 复核




camera_offline

	

摄像头离线

	

Stream Manager




camera_recovered

	

摄像头恢复

	

Stream Manager

5.3 事件可信度

不要简单使用一个总 confidence。

建议分成：

JSON
{
  "confidence": {
    "detection": 0.93,
    "tracking": 0.88,
    "vlm": 0.91,
    "fusion": 0.90
  }
}

YOLO 置信度和 VLM 置信度不是同一统计意义上的概率，不能直接相乘当成真实事件概率。

应该通过离线测试集校准最终事件阈值。

六、规则引擎设计

建议参考 miloco 的 Task + Rule 分层思路：

Task：长期目标或业务意图。

Rule：具体触发条件。

Action：触发后的动作。

Task Record：执行记录与统计。

例如：

Task：家庭入口安全监控。

Rules：

有人进入门口区域，打开入口灯。

夜间有人进入门口，发送通知。

包裹在门口停留超过 10 分钟，发送提醒。

6.1 Rule Schema
JSON
{
  "rule_id": "rule_night_person",
  "name": "夜间有人进入门口",

  "enabled": true,
  "priority": 100,

  "trigger": {
    "event_types": [
      "person_entered"
    ],
    "camera_ids": [
      "front_door"
    ],
    "zones": [
      "entrance"
    ]
  },

  "conditions": {
    "all": [
      {
        "field": "event.perception.vlm_verified",
        "operator": "eq",
        "value": true
      },
      {
        "field": "event.perception.risk",
        "operator": "neq",
        "value": "unknown"
      },
      {
        "field": "time.hour",
        "operator": "between",
        "value": [22, 6]
      }
    ]
  },

  "debounce": {
    "cooldown_seconds": 60,
    "max_triggers_per_hour": 5
  },

  "actions": [
    {
      "type": "mqtt.publish",
      "topic": "home/lights/entrance/set",
      "payload": {
        "state": "ON"
      }
    },
    {
      "type": "home_assistant.service",
      "service": "notify.mobile_app",
      "data": {
        "message": "夜间检测到门口有人"
      }
    }
  ]
}

这里 between: [22, 6] 必须实现跨午夜逻辑，不能直接使用普通数值区间比较。

6.2 规则引擎的核心能力

建议实现：

功能

	

实现要求




AND / OR

	

支持组合条件




时间窗口

	

支持时段和星期




区域过滤

	

camera + zone




事件计数

	

N 次命中




Duration

	

持续时间判定




Cooldown

	

防止重复执行




Task

	

规则归属业务任务




Guard

	

前置规则状态检查




Rule Version

	

规则版本控制




Dry Run

	

只评估不执行




Audit

	

每次命中留痕

重要：不要允许 VLM 生成的文本直接进入 Python eval 或执行任意代码。 规则条件必须经过 JSON Schema 校验，再由白名单操作符解释执行。

七、MQTT Topic 设计

建议采用统一命名规范：

Plain text
localvision/
    camera/
    detection/
    event/
    rule/
    action/
    system/
7.1 Topic 清单

Topic

	

方向

	

说明




localvision/camera/+/status

	

发布

	

摄像头在线状态




localvision/detection/+/objects

	

发布

	

YOLO 检测结果




localvision/event/+/created

	

发布

	

新事件




localvision/event/+/updated

	

发布

	

事件更新




localvision/rule/+/matched

	

发布

	

规则命中




localvision/action/+/request

	

订阅

	

动作请求




localvision/action/+/result

	

发布

	

动作结果




localvision/system/health

	

发布

	

系统健康状态

例如：

Plain text
localvision/event/front_door/created
localvision/action/entrance_light/request
7.2 MQTT 消息示例
JSON
{
  "message_id": "msg_00001",
  "event_id": "evt_00001",
  "timestamp": "2026-12-12T12:30:00+08:00",

  "action": "turn_on",

  "target": {
    "device": "entrance_light"
  },

  "payload": {
    "brightness": 80
  },

  "idempotency_key": "evt_00001_light_on"
}
7.3 MQTT QoS 策略

消息

	

QoS

	

Retain




检测帧数据

	

0

	

否




事件创建

	

1

	

否




规则命中

	

1

	

否




动作请求

	

1

	

否




设备状态

	

1

	

是




系统健康

	

0

	

否

动作执行必须使用幂等键。

MQTT QoS 1 不能保证业务层 exactly-once。Action Worker 必须持久化执行状态，避免重连或重复投递导致重复开锁、重复通知等问题。

八、Action Engine 设计

Action Engine 建议采用插件化架构。

Python
Run
class ActionProvider:


    async def execute(
        self,
        action: dict,
        context: dict
    ) -> dict:
        raise NotImplementedError

第一期实现三个 Provider：

MQTTProvider

HomeAssistantProvider

WebhookProvider

8.1 MQTT 动作
JSON
{
  "type": "mqtt.publish",
  "topic": "home/lights/entrance/set",
  "payload": {
    "state": "ON",
    "brightness": 80
  },
  "qos": 1
}
8.2 Home Assistant 动作
JSON
{
  "type": "home_assistant.service",
  "service": "light.turn_on",
  "target": {
    "entity_id": "light.entrance"
  },
  "data": {
    "brightness_pct": 80
  }
}

建议通过 HA REST API 调用：

HTTP
POST http://homeassistant:8123/api/services/light/turn_on
Authorization: Bearer YOUR_TOKEN
Content-Type: application/json
8.3 Webhook 动作
JSON
{
  "type": "webhook.post",
  "url": "http://192.168.1.20:9000/events",
  "headers": {
    "Content-Type": "application/json"
  },
  "body": {
    "event_type": "person_entered",
    "camera_id": "front_door"
  },
  "timeout": 5
}
8.4 动作安全机制

特别建议增加以下机制：

Action Allowlist：只允许预定义动作。

Action Timeout：超时自动失败。

Retry Policy：指数退避。

Idempotency：重复请求不重复执行。

Audit Log：记录动作请求、结果和触发事件。

Circuit Breaker：下游服务故障时停止持续重试。

Manual Approval：高风险动作要求人工确认。

对于门锁、门禁、报警解除等动作，第一版只允许人工确认，不允许单凭 VLM 判断自动执行。

九、REST API 设计

建议 FastAPI 提供统一管理入口。

API Base：

Plain text
http://localhost:8080/api/v1
9.1 Camera API

Method

	

Endpoint

	

功能




GET

	

/cameras

	

摄像头列表




POST

	

/cameras

	

添加 RTSP 摄像头




GET

	

/cameras/{id}

	

摄像头详情




PATCH

	

/cameras/{id}

	

更新配置




DELETE

	

/cameras/{id}

	

删除摄像头




POST

	

/cameras/{id}/test

	

测试 RTSP




GET

	

/cameras/{id}/snapshot

	

获取最新截图




POST

	

/cameras/discover

	

ONVIF 发现

ONVIF 发现建议仅在局域网内使用 WS-Discovery，设备凭据单独存储。

9.2 Detection API

Method

	

Endpoint

	

功能




GET

	

/detections

	

检测记录




GET

	

/detections/latest

	

最新检测结果




GET

	

/cameras/{id}/objects

	

摄像头当前目标




POST

	

/detector/test

	

上传图片测试 YOLO

9.3 Event API

Method

	

Endpoint

	

功能




GET

	

/events

	

事件列表




GET

	

/events/{id}

	

事件详情




POST

	

/events/{id}/feedback

	

标记误报




GET

	

/events/{id}/evidence

	

获取截图或片段




POST

	

/events/{id}/reanalyze

	

重新 VLM 分析

9.4 Rule API

Method

	

Endpoint

	

功能




GET

	

/rules

	

规则列表




POST

	

/rules

	

创建规则




PUT

	

/rules/{id}

	

更新规则




DELETE

	

/rules/{id}

	

删除规则




POST

	

/rules/{id}/test

	

模拟事件测试




POST

	

/rules/{id}/enable

	

启用规则




POST

	

/rules/{id}/disable

	

禁用规则

9.5 Action API

Method

	

Endpoint

	

功能




GET

	

/actions

	

动作列表




POST

	

/actions/test

	

测试动作




GET

	

/actions/logs

	

执行日志




POST

	

/actions/{id}/retry

	

重试失败动作

9.6 模型 API

Method

	

Endpoint

	

功能




GET

	

/models

	

模型列表




GET

	

/models/status

	

模型运行状态




POST

	

/models/detector/reload

	

重载 YOLO




POST

	

/models/vlm/switch

	

切换 VLM




POST

	

/models/vlm/test

	

测试 VLM

十、存储设计与数据保留策略

不建议将所有视频长期写入数据库。

采用三层存储：

PostgreSQL：结构化数据。

本地文件系统：截图和视频片段。

Redis：短期状态、任务队列、缓存。

10.1 数据库表

表名

	

用途

	

关键字段




cameras

	

摄像头配置

	

id、rtsp_url、enabled




zones

	

监控区域

	

camera_id、polygon




detections

	

目标检测

	

class、track_id、bbox




events

	

业务事件

	

event_id、event_type、timestamp




event_evidence

	

事件证据

	

snapshot_path、clip_path




tasks

	

长期任务

	

task_id、name、status




rules

	

自动规则

	

rule_id、conditions、actions




rule_executions

	

规则执行记录

	

rule_id、event_id、result




action_jobs

	

动作队列

	

action_id、idempotency_key、status




action_logs

	

动作审计

	

request、response、error




model_configs

	

模型配置

	

provider、model、quantization

建议所有时间统一存储 UTC，展示时再转换本地时区。

10.2 数据保留策略

数据

	

保留时间

	

说明




原始实时帧

	

仅内存

	

不持续落盘




YOLO 检测结果

	

3 天

	

高频数据




普通事件

	

30 天

	

结构化数据




重要事件

	

90 天

	

可配置




普通截图

	

7 天

	

事件关联




重要事件截图

	

30～90 天

	

用户可收藏




视频片段

	

3～7 天

	

仅事件触发保存




Action 日志

	

90 天

	

审计




系统日志

	

7 天

	

滚动日志

建议第一版：

每个事件保留 1～2 张 JPEG。

每个重要事件保存前后各 5 秒的视频。

视频片段仅在事件确认后保存。

设置全局磁盘配额，例如 10GB。

采用定时清理任务，先删除过期证据文件，再清理数据库关联记录。

10.3 视频存储建议

不需要第一期引入 MinIO。

M1 本地 SSD 足够使用：

Plain text
data/
├── snapshots/
│   └── 2026/12/12/
│       └── evt_00001.jpg
├── clips/
│   └── 2026/12/12/
│       └── evt_00001.mp4
├── logs/
└── postgres/

当需要多节点存储、远程访问或集中管理时，再引入 MinIO。

十一、M1 性能预算与容量规划

这里要区分两个指标：

检测 FPS：YOLO 每秒处理多少帧。

视频 FPS：摄像头原始视频帧率。

二者不需要一致。

例如摄像头输出 25 FPS，但 AI 只采样 2 FPS。

11.1 第一阶段性能目标
建议验证目标

指标

	

第一阶段目标




摄像头数量

	

1～2 路




原始视频

	

1080p / 15～25 FPS




YOLO 采样

	

1～2 FPS / 路




YOLO 输入

	

640×640




检测延迟

	

100～400ms




VLM 输入

	

1～2 张图片




VLM 单次延迟

	

2～8 秒




普通事件延迟

	

3～10 秒




端到端事件延迟

	

P95 小于 15 秒




系统总内存

	

控制在 12～14GB




视频缓存

	

每路 2～4 帧

这些是工程目标区间，不是保证值。尤其是 VLM 延迟，需要在实际模型、上下文和 M1 机器上进行基准测试。

11.2 不同模型的使用建议

模型

	

M1 16GB 建议




YOLO11n

	

首选




YOLO11s

	

后续精度对比




Qwen2.5-VL 3B Q4

	

首选




Qwen2.5-VL 7B Q4

	

谨慎测试




MiniCPM-V 轻量量化版

	

作为对比实验

不建议第一版同时加载多个 VLM。

11.3 VLM 吞吐量估算

假设：

单摄像头 2 FPS。

目标出现频率为每分钟 2 次。

每次事件触发一次 VLM。

VLM 平均推理时间 4 秒。

则单路摄像头：

2
×
4
=
8
 秒/分钟
2×4=8 秒/分钟

也就是说，VLM 平均每分钟只需要工作约 8 秒。

如果 4 路摄像头同时出现事件，则需要排队处理。

建议设置：

YAML
vlm:
  max_concurrency: 1
  queue_size: 8
  timeout_seconds: 15
  drop_policy: latest
  max_images_per_request: 2

注意：drop_policy: latest 只适用于尚未处理的低优先级重复分析任务；已经确认的重要事件不能静默丢弃，应进入持久化队列。

11.4 解码与推理优化

M1 上最值得优化的不是模型，而是视频管线：

尽量使用摄像头子码流。

统一将解码后的图像缩放至检测尺寸。

不要对同一路 RTSP 重复启动 FFmpeg。

使用最新帧缓冲而非 FIFO 无限排队。

YOLO 和 VLM 共享截图缓存。

VLM 使用 JPEG 压缩图片。

VLM 推理期间不要阻塞 YOLO 检测。

控制同时解码的摄像头数量。

推荐架构：

Plain text
RTSP
  |
  v
Single Decoder
  |
  +---- Latest Frame Buffer
             |
             +---- YOLO Worker
             |
             +---- Snapshot Buffer
                         |
                         +---- VLM Worker

这也是借鉴 miloco 感知流水线设计的重要部分：采集、Gate、身份/跟踪、VLM 理解必须分层，不能每个功能独立重复解码。

十二、关键技术难点与规避方案
12.1 视频解码
高优先级风险

问题：

RTSP 断流。

H.265 解码兼容性。

多路视频重复解码。

Docker 与宿主机视频加速能力不同。

解码线程阻塞。

规避：

使用 MediaMTX 做流代理。

使用 FFmpeg/PyAV 单路单解码器。

优先 RTSP TCP，降低局域网丢包影响。

设置 5～10 秒无帧检测。

指数退避重连。

使用 latest-frame 缓冲。

对摄像头子码流进行 AI 检测。

12.2 模型量化
高优先级风险

Qwen2.5-VL 3B 的量化版本要重点验证：

图像输入是否支持。

Metal 加速是否可用。

KV Cache 是否过大。

图片分辨率是否造成内存峰值。

JSON 输出是否稳定。

建议测试矩阵：

模型

	

量化

	

测试内容




Qwen2.5-VL 3B

	

Q4

	

延迟、准确率




Qwen2.5-VL 3B

	

Q5

	

内存、准确率




Qwen2.5-VL 7B

	

Q4

	

资源上限




MiniCPM-V

	

轻量量化

	

推理速度、稳定性

特别注意：不同运行时的量化格式不能直接互换。Ollama GGUF、MLX 量化权重、Core ML 模型是不同部署路径。

12.3 事件去重

这是业务准确率的关键。

规避办法：

ByteTrack 关联目标。

IoU + 时间窗口联合匹配。

Event Fingerprint。

事件状态机。

事件级冷却。

重新出现时关联原事件。

人工误报反馈机制。

不要使用单纯的 Redis SETNX 作为完整事件去重方案。它无法表达事件生命周期。

12.4 隐私保护

本地推理不代表系统天然安全。

建议：

摄像头 VLAN 与办公网络隔离。

RTSP 密码加密保存。

API 使用 Bearer Token。

MQTT 禁止匿名访问。

Webhook 目标 IP 白名单。

事件截图按需保存。

不进行人脸身份识别，除非业务有明确授权和必要性。

所有敏感动作记录审计。

默认不上传任何图片到云端。

还有一个容易忽略的问题：Webhook SSRF。

如果允许用户随意配置 Webhook URL，攻击者可能利用它访问本机或局域网其他设备。必须对 URL 的 IP、DNS 解析结果、重定向和访问端口进行限制。

12.5 断网降级

建议设计四种运行模式：

状态

	

行为




NORMAL

	

YOLO + VLM + Rule + Action




VLM_UNAVAILABLE

	

YOLO + 基础规则




MQTT_UNAVAILABLE

	

事件本地持久化，动作待发送




CAMERA_UNAVAILABLE

	

标记离线，触发告警

尤其是 VLM 不可用时，不能停止整个监控系统。

例如：

Plain text
检测到 person
    |
    +-- VLM 正常
    |      |
    |      +-- 语义复核
    |      +-- 触发高级规则
    |
    +-- VLM 不可用
           |
           +-- 保留 person_entered
           +-- 触发基础检测规则
           +-- 记录 VLM 降级状态

但高风险动作必须要求 VLM 复核或人工确认，不能在降级模式下绕过安全门槛。

12.6 Docker 与 Apple Silicon 的特殊问题

这是部署阶段必须处理的问题。

问题

	

解决办法




容器无法直接使用 Metal

	

AI 推理放宿主机




容器无法直接访问 Core ML

	

原生 macOS 推理服务




容器内访问本机服务

	

host.docker.internal




ARM64 镜像兼容

	

优先选择多架构镜像




统一内存耗尽

	

限制模型并发和 Docker 内存




CPU 抢占

	

限制解码和工作线程

我的建议是：Docker 不负责 AI 算力，Docker 负责系统编排；macOS 负责 AI 算力。

十三、从 Demo 到生产的实施路线

建议分六个阶段，每个阶段都有明确的验收标准。

Phase 1：基础视频接入

第 1 周

实现：

MediaMTX 部署。

RTSP 摄像头添加。

ONVIF 设备发现。

FFmpeg 拉流和断线重连。

Web 页面查看截图。

验收：连续运行 24 小时，1 路 1080p RTSP 不发生持续性内存增长。

Phase 2：YOLO 实时检测

第 2 周

实现：

YOLO11n。

ByteTrack。

区域检测。

人、车、宠物检测。

Detection API。

验收：1 路摄像头达到 1～2 FPS 采样，检测结果可视化。

Phase 3：本地 VLM

第 3 周

实现：

Ollama / Qwen2.5-VL 3B。

VLM Gateway。

JSON Schema 输出。

候选事件触发。

超时和失败降级。

验收：不访问外部推理 API，可以完成场景理解。

Phase 4：事件与规则

第 4 周

实现：

Event Store。

Event Fingerprint。

状态机。

Rule Engine。

Task + Rule 管理。

Dry Run。

验收：连续 30 分钟人员进出测试，不产生明显重复事件。

Phase 5：Action 联动

第 5 周

实现：

MQTT。

Home Assistant。

Webhook。

动作审计。

幂等执行。

故障重试。

验收：检测到人员进入指定区域，自动打开 HA 灯光，并生成执行记录。

Phase 6：稳定性与生产化

第 6～8 周

实现：

多摄像头。

模型切换。

性能监控。

数据保留。

权限控制。

故障恢复。

OpenClaw Adapter。

验收：72 小时稳定运行，断网、断流、模型退出均能自动恢复或进入安全降级模式。

十四、Web 管理界面建议

建议第一版 Web UI 采用 React + Vite，包含以下页面：

LocalVision Dashboard

设计参考
2

在线摄像头

12

今日事件

3

启用规则

OK

本地模型状态

页面规划

摄像头管理：RTSP、ONVIF、实时截图、区域编辑

AI 感知：检测框、目标跟踪、VLM 解释

事件中心：时间线、截图、误报反馈

自动化规则：条件、动作、冷却时间

Action 中心：MQTT、HA、Webhook

性能中心：FPS、延迟、内存、模型队列

十五、OpenClaw 插件化扩展

建议在核心业务稳定后增加 OpenClaw Adapter。

不要让 OpenClaw 直接读取 RTSP 或执行 YOLO，而是暴露已经封装好的业务能力。

例如：

Plain text
OpenClaw
   |
   v
LocalVision Plugin
   |
   +-- list_cameras()
   |
   +-- get_recent_events()
   |
   +-- analyze_camera()
   |
   +-- get_event_evidence()
   |
   +-- list_rules()
   |
   +-- enable_rule()
   |
   +-- execute_approved_action()

可以定义以下 Skills：

Skill

	

能力




localvision-camera

	

查询摄像头




localvision-events

	

查询监控事件




localvision-scene

	

主动场景理解




localvision-rules

	

管理规则




localvision-actions

	

执行授权动作




localvision-health

	

查询系统状态

例如用户可以对 OpenClaw 说：

昨天晚上门口有没有人停留超过五分钟？

OpenClaw 调用 get_recent_events()，由 LocalVision 返回事件和时间线。

或者：

如果晚上十点后有人进入院子，就打开院灯并通知我。

OpenClaw 可以调用规则创建 API，但必须经过规则校验和用户授权。

特别提醒： 小米 Miloco 仓库当前 README 标注了非商业使用限制，若借鉴其代码而非仅借鉴架构思想，需要先核查 LICENSE 和第三方依赖的许可条件。独立实现自己的 RTSP/ONVIF、事件引擎和 Action Engine，可以降低不必要的代码许可耦合。
XiaoMi/xiaomi-miloco: Xiaomi Miloco · GitHub
+1

十六、建议的最终技术选型

我会将第一版技术栈固定为：

层次

	

技术

	

选择理由




摄像头协议

	

RTSP + ONVIF

	

厂商中立




视频代理

	

MediaMTX

	

统一流管理




视频解码

	

FFmpeg / PyAV

	

成熟、可控




目标检测

	

YOLO11n

	

轻量检测




目标跟踪

	

ByteTrack

	

减少重复目标




检测运行时

	

ONNX Runtime / Core ML

	

根据 M1 实测选择




VLM

	

Qwen2.5-VL 3B

	

本地语义理解




VLM Runtime

	

Ollama / MLX

	

统一 Gateway




API

	

FastAPI

	

Python AI 生态




消息队列

	

Redis

	

内部异步处理




IoT 消息

	

Mosquitto

	

MQTT




数据库

	

PostgreSQL

	

事件和规则




前端

	

React + Vite

	

管理界面




容器管理

	

Docker Compose

	

一键部署




Agent

	

OpenClaw Adapter

	

可选智能体入口

最终架构决策

我建议第一版坚持五个原则：

一条视频流只解码一次。 YOLO、VLM 和录像共享帧缓存。

YOLO 高频，VLM 低频。 先检测，再理解。

事件状态机优先于简单去重。 解决目标持续出现、遮挡和重新进入问题。

Rule Engine 与 Agent 解耦。 确定性自动化不能依赖 LLM。

推理原生、基础设施容器化。 充分利用 Apple Silicon Metal。

第一版应该实现的最小闭环
Plain text
RTSP 摄像头
    ↓
MediaMTX
    ↓
FFmpeg
    ↓
YOLO11n
    ↓
ByteTrack
    ↓
人员进入门口区域
    ↓
事件去重
    ↓
Qwen2.5-VL 3B
    ↓
确认有人进入
    ↓
Rule Engine
    ↓
MQTT
    ↓
Home Assistant
    ↓
打开入口灯 + 手机通知

这条链路打通，就已经具备了一个真正可用的本地 AIoT 智能监控系统，而不是单纯的目标检测 Demo。

我的资源配置建议： 第一阶段先以 1 路摄像头、YOLO11n、Qwen2.5-VL 3B、2 FPS 采样为基线。把端到端 P95 延迟、误报率、内存峰值、断流恢复时间测出来，再决定是否扩展到 2～4 路摄像头。

参考资料：

XiaoMi/xiaomi-miloco GitHub 仓库

Miloco 感知流水线设计文档

Miloco RTSP 接入架构 PR

Miloco 配置参数参考

这套方案最重要的不是模型有多大，而是把视频感知、事件理解、确定性决策、设备执行设计成可独立运行、可观测、可替换的四个层次。

ChatGPT can make mistakes. Check important info.
Latest response




Think