"""Loopback-only S3 accounting exercise. Synthetic usage is not a price forecast."""

import asyncio
import json
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from devpilot.application.bootstrap import create_fake_client
from devpilot.evals.batches import Limits, execute, make_plan, read, report, run_sample
from devpilot.settings import Settings


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        index = self.server.calls
        self.server.calls += 1
        if index >= len(self.server.replies):
            self.send_error(400)
            return
        content = json.dumps(self.server.replies[index])
        body = json.dumps(
            {
                "id": "synthetic",
                "created": 0,
                "model": "loopback",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {
                    "prompt_tokens": 13,
                    "completion_tokens": 7,
                    "total_tokens": 20,
                },
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


async def check(root, backend):
    fake = create_fake_client()
    answers = [
        {},  # Force one billed classification retry.
        {"intent": "explain", "goal": "启动"},
        {"intent": "diagnose", "goal": "连接失败"},
        {
            "intent": "feature",
            "goal": "排序",
            "draft": {
                "title": "排序",
                "description": "商品列表排序",
                "acceptance_criteria": ["按名称排序"],
            },
        },
        {"intent": "unclear", "goal": "澄清", "questions": ["哪个模块？"]},
        {"intent": "unsupported", "goal": "部署"},
        {"answer": "Order", "citations": [{"path": "app/models/order.py", "line": 11}]},
    ]
    for _ in range(8):
        reply = await fake.chat([])
        answers.append(reply.decision.model_dump(exclude_none=True))
    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        server.calls = 0
        server.replies = answers
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            cfg = Settings(
                _env_file=None,
                api_key="offline-synthetic",
                model="loopback",
                llm_backend=backend,
                base_url=f"http://127.0.0.1:{server.server_port}/v1",
                runs_root=str(root / "runs"),
                workspace_root=str(root / "ws"),
                skill_mode="off",
                skill_name=None,
                max_llm_requests=12,
            )
            plan = make_plan(
                cfg, "preflight", "0000000", Limits(30, 1000000, 3000000, 240, 1, 2)
            )
            batch = await execute(cfg, plan, "pilot", run_sample, limit=2)
            assert batch["requests"] == 3 and batch["counts"]["PENDING"] == 5, batch
            batch = await execute(cfg, plan, "pilot", run_sample, resume=True)
            assert batch == report(read(root / "runs/batches/pilot.json"))
            assert batch["requests"] == server.calls == 15, batch
            assert batch["micro_usd"] == 405 and batch["known_tokens"] == 300
            assert (
                batch["counts"]["PASS"] == 6 and batch["counts"]["NOT_EVALUATED"] == 1
            ), batch
            assert batch["rows"][5]["stage"] == "review"
            assert batch["projections"]["development"]["low_micro_usd"] == 3240
            print(
                backend,
                "loopback only",
                batch["counts"],
                server.calls,
                "metered requests",
            )
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    for mode in ("openai", "langchain"):
        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(check(Path(tmp).resolve(), mode))
