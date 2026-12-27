import os
import json
import hmac
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ.get("KIYARA_OLLAMA_PROXY_TOKEN", "")
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
ALLOWED_MODEL = "llama3:latest"
MAX_BODY = 1024 * 1024
PORT = 11435


class ProxyHandler(BaseHTTPRequestHandler):
    server_version = "KIYARA-Secure-Proxy"
    sys_version = ""

    def send_json(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        # Never log tokens, prompts, customer messages, or response bodies.
        return

    def do_GET(self):
        self.send_json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path != "/api/chat":
            self.send_json(404, {"error": "Not found"})
            return

        supplied = self.headers.get("Authorization", "")
        expected = "Bearer " + TOKEN

        if not TOKEN or not hmac.compare_digest(supplied, expected):
            self.send_json(401, {"error": "Unauthorized"})
            return

        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("application/json"):
            self.send_json(415, {"error": "JSON required"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(400, {"error": "Invalid content length"})
            return

        if length <= 0 or length > MAX_BODY:
            self.send_json(413, {"error": "Request size not allowed"})
            return

        try:
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))

            if not isinstance(payload, dict):
                raise ValueError("Invalid payload")

            if set(payload) - {"model", "messages", "stream", "options"}:
                raise ValueError("Unsupported request fields")

            if payload.get("model") != ALLOWED_MODEL:
                raise ValueError("Model not allowed")

            if payload.get("stream") is not False:
                raise ValueError("Streaming is disabled")

            messages = payload.get("messages")
            if not isinstance(messages, list) or not messages or len(messages) > 30:
                raise ValueError("Invalid messages")

            for item in messages:
                if not isinstance(item, dict):
                    raise ValueError("Invalid message")
                if item.get("role") not in ("system", "user", "assistant"):
                    raise ValueError("Invalid message role")
                if not isinstance(item.get("content"), str):
                    raise ValueError("Invalid message content")
                if len(item["content"]) > 12000:
                    raise ValueError("Message too long")

            options = payload.get("options", {})
            if not isinstance(options, dict):
                raise ValueError("Invalid options")

            clean_payload = {
                "model": ALLOWED_MODEL,
                "messages": messages,
                "stream": False,
                "options": {
                    "temperature": 0.2,
                    "num_predict": 180
                }
            }

            request_data = json.dumps(clean_payload).encode("utf-8")
            request = urllib.request.Request(
                OLLAMA_URL,
                data=request_data,
                headers={"Content-Type": "application/json"},
                method="POST"
            )

            with urllib.request.urlopen(request, timeout=190) as response:
                result = response.read(2 * 1024 * 1024 + 1)

            if len(result) > 2 * 1024 * 1024:
                self.send_json(502, {"error": "AI response too large"})
                return

            parsed = json.loads(result.decode("utf-8"))
            answer = parsed.get("message", {}).get("content", "")

            if not isinstance(answer, str) or not answer.strip():
                self.send_json(502, {"error": "Invalid AI response"})
                return

            self.send_json(200, parsed)

        except urllib.error.HTTPError as exc:
            self.send_json(502, {"error": "AI service rejected the request"})
        except (urllib.error.URLError, TimeoutError):
            self.send_json(502, {"error": "AI service unavailable"})
        except (ValueError, TypeError, KeyError, UnicodeError, json.JSONDecodeError):
            self.send_json(400, {"error": "Invalid request"})
        except Exception:
            self.send_json(500, {"error": "Proxy internal error"})


if __name__ == "__main__":
    if not TOKEN or len(TOKEN) < 40:
        raise SystemExit("Secure proxy token is missing or invalid.")

    server = ThreadingHTTPServer(("127.0.0.1", PORT), ProxyHandler)
    server.daemon_threads = True
    print("KIYARA secure Ollama proxy listening on 127.0.0.1:11435")
    print("Only authenticated /api/chat requests are allowed.")
    server.serve_forever()
