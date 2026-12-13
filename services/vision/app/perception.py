"""感知层：YOLO 检测、IoU 跟踪、区域判定、事件状态机。"""
from __future__ import annotations

import time

import cv2
import numpy as np

COCO80 = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat",
    "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack",
    "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball",
    "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket",
    "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair",
    "couch", "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier",
    "toothbrush",
]


def iou(a, b) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    return inter / max(1e-6, area_a + area_b - inter)


def point_in_poly(x: float, y: float, poly: list[list[float]]) -> bool:
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-12) + xi:
            inside = not inside
        j = i
    return inside


class Detector:
    """YOLO11n ONNX（ultralytics 导出格式，输出 [1, 4+nc, N]）。"""

    def __init__(self, model_path: str, conf: float = 0.45, iou_thr: float = 0.5, size: int = 640):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.conf = conf
        self.iou_thr = iou_thr
        self.size = size

    def _letterbox(self, img):
        h, w = img.shape[:2]
        r = min(self.size / h, self.size / w)
        nw, nh = int(round(w * r)), int(round(h * r))
        resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((self.size, self.size, 3), 114, dtype=np.uint8)
        dx, dy = (self.size - nw) // 2, (self.size - nh) // 2
        canvas[dy:dy + nh, dx:dx + nw] = resized
        return canvas, r, dx, dy

    def detect(self, frame, classes: list[str] | None = None) -> list[dict]:
        if frame.shape[1] > 960:
            scale = 960 / frame.shape[1]
            frame = cv2.resize(frame, (960, int(frame.shape[0] * scale)), interpolation=cv2.INTER_AREA)
        canvas, ratio, dx, dy = self._letterbox(frame)
        blob = canvas[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        preds = self.session.run(None, {self.input_name: blob})[0]
        preds = np.squeeze(preds)
        if preds.ndim != 2:
            return []
        if preds.shape[0] < preds.shape[1]:
            preds = preds.T  # (8400, 84)

        boxes_xywh = preds[:, :4]
        scores = preds[:, 4:]
        cls_ids = scores.argmax(axis=1)
        confs = scores[np.arange(scores.shape[0]), cls_ids]

        keep = confs >= self.conf
        if not np.any(keep):
            return []
        boxes_xywh, cls_ids, confs = boxes_xywh[keep], cls_ids[keep], confs[keep]

        if classes:
            allowed = {COCO80.index(c) for c in classes if c in COCO80}
            mask = np.isin(cls_ids, list(allowed))
            boxes_xywh, cls_ids, confs = boxes_xywh[mask], cls_ids[mask], confs[mask]
            if boxes_xywh.shape[0] == 0:
                return []

        # cx,cy,w,h -> x,y,w,h（letterbox 坐标）
        rects = []
        for cx, cy, bw, bh in boxes_xywh:
            rects.append([float(cx - bw / 2), float(cy - bh / 2), float(bw), float(bh)])
        idxs = cv2.dnn.NMSBoxes(rects, confs.astype(float).tolist(), self.conf, self.iou_thr)
        if len(idxs) == 0:
            return []

        h, w = frame.shape[:2]
        out = []
        for i in np.array(idxs).flatten():
            x, y, bw, bh = rects[int(i)]
            x1 = max(0.0, (x - dx) / ratio) / w
            y1 = max(0.0, (y - dy) / ratio) / h
            x2 = min(float(w), (x + bw - dx) / ratio) / w
            y2 = min(float(h), (y + bh - dy) / ratio) / h
            out.append({
                "class": COCO80[int(cls_ids[int(i)])],
                "confidence": round(float(confs[int(i)]), 4),
                "bbox": [round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4)],
            })
        return out


class _Track:
    def __init__(self, tid: int, bbox, cls: str, now: float):
        self.id = tid
        self.bbox = bbox
        self.cls = cls
        self.last_seen = now
        self.hits = 1
        self.matched = True


class IoUTracker:
    """轻量 IoU 跟踪器，替代 ByteTrack：够用、无额外依赖。"""

    def __init__(self, iou_thr: float = 0.3, max_age: float = 2.5):
        self.iou_thr = iou_thr
        self.max_age = max_age
        self.tracks: list[_Track] = []
        self.next_id = 1

    def update(self, dets: list[dict], now: float) -> list[tuple[dict, int]]:
        for t in self.tracks:
            t.matched = False
        results: list[tuple[dict, int]] = []
        for det in dets:
            best, best_iou = None, 0.0
            for t in self.tracks:
                if t.matched or t.cls != det["class"]:
                    continue
                score = iou(t.bbox, det["bbox"])
                if score > best_iou:
                    best, best_iou = t, score
            if best is not None and best_iou >= self.iou_thr:
                best.bbox = det["bbox"]
                best.last_seen = now
                best.hits += 1
                best.matched = True
                results.append((det, best.id))
            else:
                track = _Track(self.next_id, det["bbox"], det["class"], now)
                self.next_id += 1
                self.tracks.append(track)
                results.append((det, track.id))
        self.tracks = [t for t in self.tracks if t.matched or (now - t.last_seen) <= self.max_age]
        return results


class PresenceState:
    """ABSENT → CANDIDATE → PRESENT → ABSENT 状态机，解决持续出现/遮挡导致的事件风暴。"""

    def __init__(self, hits_required: int = 2, exit_seconds: float = 3.0, stay_seconds: float = 15.0):
        self.hits_required = hits_required
        self.exit_seconds = exit_seconds
        self.stay_seconds = stay_seconds
        self.mem: dict[tuple, dict] = {}

    def step(self, key: tuple, present: bool, now: float) -> list[tuple[str, dict]]:
        st = self.mem.setdefault(key, {
            "state": "ABSENT", "hits": 0, "last_seen": 0.0,
            "first_seen": 0.0, "stay_emitted": False, "session": 0,
        })
        events: list[tuple[str, dict]] = []

        if present:
            st["hits"] += 1
            st["last_seen"] = now
            if st["state"] == "ABSENT" and st["hits"] >= self.hits_required:
                st["state"] = "PRESENT"
                st["first_seen"] = now
                st["stay_emitted"] = False
                st["session"] += 1
                events.append(("entered", {"dwell_seconds": 0.0, "session": st["session"]}))
            elif st["state"] == "PRESENT":
                dwell = now - st["first_seen"]
                if not st["stay_emitted"] and dwell >= self.stay_seconds:
                    st["stay_emitted"] = True
                    events.append(("stayed", {"dwell_seconds": round(dwell, 1), "session": st["session"]}))
        else:
            if st["state"] == "PRESENT" and (now - st["last_seen"]) >= self.exit_seconds:
                st["state"] = "ABSENT"
                st["hits"] = 0
                events.append(("exited", {
                    "dwell_seconds": round(now - st["first_seen"], 1),
                    "session": st["session"],
                }))
            elif st["state"] == "ABSENT":
                st["hits"] = max(0, st["hits"] - 1)

        # 清理长时间无更新的轨迹，避免内存增长
        if len(self.mem) > 500:
            for k in [k for k, v in self.mem.items() if now - v["last_seen"] > 300]:
                self.mem.pop(k, None)
        return events


def class_slug(cls: str) -> str:
    if cls == "person":
        return "person"
    if cls in ("car", "truck", "bus", "motorcycle", "bicycle"):
        return "vehicle"
    if cls in ("cat", "dog"):
        return "pet"
    return "object"


def zone_of(bbox: list[float], zones: list[dict]) -> str:
    if not zones:
        return "default"
    cx = (bbox[0] + bbox[2]) / 2
    cy = bbox[3]  # 目标底部中心，判断“站在哪个区域”更准
    for z in zones:
        if point_in_poly(cx, cy, z.get("polygon", [])):
            return z.get("id", "default")
    return "outside"
