"""Local HTTP-only lifecycle fixture. Uses ephemeral loopback ports and no GPU."""

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock, Thread


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data, kind="application/json", status=200):
        body = data.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self.reply("{}")
        values = {
            "num_requests_running": 0,
            "num_requests_waiting": 0,
            "kv_cache_usage_perc": 0,
            "nixl_num_failed_transfers": 0,
            "nixl_num_kv_expired_reqs": 0,
            "nixl_num_notifications_after_expiry": 0,
            "num_preemptions": 0,
            "nixl_bytes_transferred_sum": self.server.total,
        }
        self.reply(
            "process_start_time_seconds 42\n"
            + "".join(f"vllm:{key} {value}\n" for key, value in values.items()),
            "text/plain",
        )

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        key = self.headers["X-Request-Id"]
        meta = body.get("kv_transfer_params", {})
        if body["model"] != "qwen32-fp8":
            return self.reply("wrong alias", status=400)
        if self.server.role == "P":
            if body["max_tokens"] != 1 or meta.get("transfer_id") != key:
                return self.reply("bad prefill", status=400)
            return self.reply(
                json.dumps(
                    {
                        "kv_transfer_params": {
                            "do_remote_prefill": True,
                            "remote_block_ids": [1, 3],
                            "transfer_id": key,
                        }
                    }
                )
            )
        if self.server.role == "D":
            if meta.get("transfer_id") != key or meta.get("remote_block_ids") != [1, 3]:
                return self.reply("bad handoff", status=400)
            with self.server.lock:
                self.server.total += len(body["prompt"]) * 262144
        time.sleep(0.03)
        line = 'data: {"choices":[{"token_ids":[1234]}]}\n\n'
        self.reply(line * body["max_tokens"] + "data: [DONE]\n\n", "text/event-stream")


def start(role):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.total, server.role, server.lock = 0, role, Lock()
    Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    return server
