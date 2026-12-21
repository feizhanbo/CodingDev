"""Offline two-worker exercise using a loopback model and genuine worker processes."""

import argparse
import json
import re
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from devpilot.settings import Settings
from devpilot.web.server import create_app
from fastapi.testclient import TestClient


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        prompts = json.loads(self.rfile.read(int(self.headers["Content-Length"])))[
            "messages"
        ]
        if "IntentResult" in prompts[0]["content"]:
            name = json.loads(prompts[-1]["content"])[-1]["content"]
            draft = {
                "title": name,
                "description": name,
                "acceptance_criteria": ["新增测试"],
            }
            result = {"intent": "feature", "goal": name, "draft": draft}
        else:
            name = re.search(r"Task: (sample_[a-f0-9]+)", str(prompts))[1]
            steps = [
                {
                    "action": {
                        "tool": "repo.read_file",
                        "arguments": {"path": "values.py"},
                    }
                },
                {
                    "action": {
                        "tool": "code.create_file",
                        "arguments": {
                            "path": f"tests/test_{name}.py",
                            "content": f"def test_{name}(): assert 2+2 == 4\n",
                        },
                    }
                },
                {"action": {"tool": "test.run", "arguments": {}}},
                {"finish": {"summary": name, "risk": "low"}},
            ]
            index = self.server.counts.get(name, 0)
            self.server.counts[name] = index + 1
            result = steps[min(index, 3)]
        message = {"role": "assistant", "content": json.dumps(result)}
        body = json.dumps(
            {
                "id": "offline",
                "created": 0,
                "model": "offline",
                "object": "chat.completion",
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)


def pair(root, port):
    repo = root / "example"
    repo.mkdir()
    (repo / "values.py").write_text("x=1\n")
    (repo / "test_values.py").write_text("def test_one(): assert 1\n")
    settings = Settings(
        _env_file=None,
        api_key="offline",
        base_url=f"http://127.0.0.1:{port}",
        llm_backend="openai",
        model="offline",
        nl_enabled=True,
        test_python=sys.executable,
        base_repo=str(repo),
        workspace_root=str(root / "ws"),
        runs_root=str(root / "runs"),
        worker_slots=2,
        max_llm_requests=6,
        max_run_seconds=75,
    )
    with TestClient(create_app(settings)) as client:
        jobs = []
        for _ in range(2):
            name = "sample_" + uuid.uuid4().hex[:8]
            r = client.post(
                "/api/conversations", json={"message": name, "key": uuid.uuid4().hex}
            )
            url = "/api/conversations/" + r.json()["id"]
            body = {"revision": 1, "key": uuid.uuid4().hex}
            r = client.post(url + "/execute", json=body)
            assert r.status_code == 202, r.text
            jid = r.json()["job_id"]
            assert client.post(url + "/execute", json=body).json()["job_id"] == jid
            jobs.append((name, url, jid))
        intervals = []
        for name, url, jid in jobs:
            for _ in range(500):
                j = client.get("/api/jobs/" + jid).json()
                if j["status"] not in {"queued", "running", "waiting"}:
                    break
                time.sleep(0.2)
            assert j["status"] == "completed", (jid, j.get("error"))
            events = client.get("/api/jobs/" + jid + "/events").json()["events"]
            intervals.append((events[0]["timestamp"], events[-1]["timestamp"]))
            r = client.post(
                url + "/review",
                json={"job_id": jid, "revision": 1, "accept": True, "checked": [0]},
            )
            assert r.is_success, r.text
            patch = client.get(url + "/export/0")
            assert patch.is_success and name.encode() in patch.content
            assert all(
                other.encode() not in patch.content
                for other, _, _ in jobs
                if name != other
            )
        assert max(a for a, b in intervals) < min(b for a, b in intervals), intervals


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pairs", type=int, default=1)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        server.counts = {}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for i in range(args.pairs):
            with tempfile.TemporaryDirectory() as tmp:
                pair(Path(tmp), server.server_port)
            print(f"{i + 1}/{args.pairs} pairs passed", flush=True)
        server.shutdown()
