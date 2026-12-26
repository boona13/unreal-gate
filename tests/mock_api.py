"""A pretend model server, so the real `codex` and `claude` programs can be tested without an account, a network or a cost.

The "model" asks for the shell commands it was given, one after the other, and then says "done".
It speaks just enough of the OpenAI Responses API and of the Anthropic Messages API for that.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class MockApi:
    def __init__(self, commands, extra=None):
        self.commands = commands  # shell commands the pretend model runs
        self.extra = extra or {}  # more arguments for the shell tool, e.g. sandbox_permissions
        self.requests = []  # every request body, to look at afterwards
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_HEAD(self):
                self.answer(200, "text/plain", b"")

            def do_GET(self):
                self.answer(200, "application/json", b'{"data": [], "models": [], "object": "list"}')

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = {}
                if self.path.split("?")[0].endswith("/responses"):
                    api.requests.append(body)
                    self.events(api.openai(body))
                elif self.path.split("?")[0].endswith("/messages"):
                    api.requests.append(body)
                    self.events(api.anthropic(body))
                else:
                    self.answer(200, "application/json", b'{"input_tokens": 1}')

            def events(self, events):
                text = "".join("event: %s\ndata: %s\n\n" % (e["type"], json.dumps(e)) for e in events)
                self.answer(200, "text/event-stream", text.encode())

            def answer(self, code, kind, data):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()

    def results(self):
        """what the shell tool answered, as the pretend model saw it"""
        out = []
        for item in (self.requests[-1].get("input") or []) if self.requests else []:
            if isinstance(item, dict) and item.get("type") == "function_call_output":
                out.append(json.dumps(item["output"]) if not isinstance(item["output"], str) else item["output"])
        for m in (self.requests[-1].get("messages") or []) if self.requests else []:
            for part in m["content"] if isinstance(m["content"], list) else []:
                if part.get("type") == "tool_result":
                    c = part.get("content")
                    out.append(c if isinstance(c, str) else json.dumps(c))
        return out

    def openai(self, body):
        done = sum(
            1 for i in body.get("input", []) if isinstance(i, dict) and i.get("type") == "function_call_output"
        )
        names = [t.get("name") for t in body.get("tools", [])]
        if done < len(self.commands) and names:
            tool = "exec_command" if "exec_command" in names else "shell_command"
            args = dict(self.extra, **{"cmd" if tool == "exec_command" else "command": self.commands[done]})
            item = {
                "type": "function_call",
                "id": "fc_%d" % done,
                "call_id": "call_%d" % done,
                "name": tool,
                "arguments": json.dumps(args),
            }
        else:
            item = {
                "type": "message",
                "id": "msg",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "done"}],
            }
        usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
        yield {"type": "response.created", "response": {"id": "r%d" % done}}
        yield {"type": "response.output_item.done", "output_index": 0, "item": item}
        yield {"type": "response.completed", "response": {"id": "r%d" % done, "usage": usage}}

    def anthropic(self, body):
        parts = [p for m in body.get("messages", []) if isinstance(m["content"], list) for p in m["content"]]
        done = sum(1 for p in parts if p.get("type") == "tool_result")
        tools = [t.get("name") for t in body.get("tools", [])]
        yield {
            "type": "message_start",
            "message": {
                "id": "m%d" % done,
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": body.get("model", "x"),
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        }
        if done < len(self.commands) and "Bash" in tools:
            args = dict(self.extra, command=self.commands[done], description="Test command")
            yield {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": "toolu_%d" % done, "name": "Bash", "input": {}},
            }
            yield {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": json.dumps(args)},
            }
            stop = "tool_use"
        else:
            yield {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}
            yield {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "done"}}
            stop = "end_turn"
        yield {"type": "content_block_stop", "index": 0}
        yield {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {"output_tokens": 1},
        }
        yield {"type": "message_stop"}
