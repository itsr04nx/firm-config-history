# NOTE: secrets in this mirror are redacted by firm-config-snapshot
#!/usr/bin/env python3
"""Minimal OpenAI-compatible HTTP bridge for local `agy` CLI."""
import json
import os
import subprocess
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.getenv("AGY_BRIDGE_HOST", "100.72.142.64")
PORT = int(os.getenv("AGY_BRIDGE_PORT", "4100"))
API_KEY =<REDACTED>
AGY_BIN = os.getenv("AGY_BIN", "/home/ubuntu/.local/bin/agy")
TIMEOUT_S = int(os.getenv("AGY_TIMEOUT_S", "120"))

MODELS = [
    "gemini-helium-high",
    "gemini-helium-xhigh",
    "gemini-helium-medium",
    "gemini-helium-low",
    "gemini-4-hydrogen-high",
    "gemini-4-hydrogen-xhigh",
    "gemini-4-hydrogen-medium",
    "gemini-4-hydrogen-low",
]


def _messages_to_prompt(messages: list) -> str:
    parts = []
    for m in messages or []:
        role = (m.get("role") or "user").upper()
        content = m.get("content", "")
        if isinstance(content, list):
            texts = [
                c.get("text", "")
                for c in content
                if isinstance(c, dict) and c.get("type") in ("text", "input_text")
            ]
            content = "\n".join(texts)
        parts.append(f"{role}:\n{content}")
    return "\n\n".join(parts).strip()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, code: int, obj: dict):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self) -> bool:
        if not API_KEY:
            return True
        auth = self.headers.get("Authorization", "")
        if auth == f"Bearer {API_KEY}":
            return True
        self._send_json(401, {"error": {"message": "Unauthorized", "type": "auth_error"}})
        return False

    def do_GET(self):
        if self.path in ("/health", "/v1/health"):
            return self._send_json(200, {"status": "ok"})
        if not self._check_auth():
            return
        if self.path in ("/v1/models", "/models"):
            now = int(time.time())
            return self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {"id": m, "object": "model", "created": now, "owned_by": "google-agy"}
                        for m in MODELS
                    ],
                },
            )
        self._send_json(404, {"error": {"message": "Not found"}})

    def do_POST(self):
        if not self._check_auth():
            return
        if self.path not in ("/v1/chat/completions", "/chat/completions"):
            return self._send_json(404, {"error": {"message": "Not found"}})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception as exc:
            return self._send_json(400, {"error": {"message": f"Invalid JSON: {exc}"}})

        model = (req.get("model") or "gemini-4-hydrogen-low").strip()
        if model not in MODELS:
            return self._send_json(400, {"error": {"message": f"Unsupported model: {model}"}})
        prompt = _messages_to_prompt(req.get("messages") or [])
        if not prompt:
            return self._send_json(400, {"error": {"message": "Empty prompt/messages"}})

        try:
            proc = subprocess.run(
                [AGY_BIN, "--model", model, "--output-format", "json", f"-p={prompt}"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                cwd="/tmp",
            )
        except subprocess.TimeoutExpired:
            return self._send_json(504, {"error": {"message": "agy CLI timed out"}})
        except Exception as exc:
            return self._send_json(500, {"error": {"message": f"agy CLI error: {exc}"}})

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()[:400]
            return self._send_json(502, {"error": {"message": f"agy failed ({proc.returncode}): {err}"}})

        try:
            data = json.loads(proc.stdout)
        except Exception:
            data = {"response": proc.stdout.strip(), "usage": {}}

        text = (data.get("response") or "").rstrip("\n")
        u = data.get("usage") or {}
        usage = {
            "prompt_tokens": int(u.get("input_tokens") or 0),
            "completion_tokens": int(u.get("output_tokens") or 0),
            "total_tokens": int(u.get("total_tokens") or 0),
        }
        cid = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())

        if req.get("stream"):
            chunk1 = {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}],
            }
            chunk2 = {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": usage,
            }
            payload = (
                f"data: {json.dumps(chunk1)}\n\n"
                f"data: {json.dumps(chunk2)}\n\n"
                "data: [DONE]\n\n"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return

        self._send_json(
            200,
            {
                "id": cid,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": text},
                        "finish_reason": "stop",
                    }
                ],
                "usage": usage,
            },
        )


if __name__ == "__main__":
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.serve_forever()
