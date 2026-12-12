"""极简 webhook 接收端：模拟 Home Assistant / 告警平台，记录每个动作请求。"""
import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OUT = "/data/actions.jsonl"
os.makedirs("/data", exist_ok=True)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            body = {"raw": raw.decode(errors="replace")}
        record = {"received_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "path": self.path, "body": body}
        with open(OUT, "a", encoding="utf-8") as fp:
            fp.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def do_GET(self):  # noqa: N802
        if self.path == "/actions":
            try:
                with open(OUT, encoding="utf-8") as fp:
                    items = [json.loads(line) for line in fp if line.strip()]
            except FileNotFoundError:
                items = []
            payload = json.dumps({"count": len(items), "items": items[-20:]}, ensure_ascii=False).encode()
        else:
            payload = json.dumps({"status": "ok", "hint": "POST /actions"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
