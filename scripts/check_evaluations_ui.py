"""Exercise the real local batch API and browser without calling a model."""

import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1] / "devpilot"
PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

START = """
from pathlib import Path
import asyncio, sys, uvicorn
from devpilot.evals.batches import execute, make_plan
from devpilot.settings import Settings
from devpilot.web.server import create_app
tmp=Path(sys.argv[1])
cfg=Settings(_env_file=None,api_key="",model="fake",runs_root=str(tmp/"runs"),
             workspace_root=str(tmp/"ws"))
async def synthetic(*_):
    return {"status":"FAIL","stage":"visible","run_id":"run_abcdef12"}
asyncio.run(execute(cfg,make_plan(cfg,"smoke","abcd123",None),"ui-test",synthetic,limit=1))
uvicorn.run(create_app(cfg),host="127.0.0.1",port=int(sys.argv[2]),log_level="warning")
"""


def check(tmp):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with subprocess.Popen([PYTHON, "-c", START, tmp, str(port)], cwd=ROOT) as server:
        try:
            for _ in range(150):
                try:
                    with urlopen(url + "/api/evaluations", timeout=2) as res:
                        batch = json.load(res)[0]
                    break
                except OSError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("Server did not start")
            assert batch["counts"]["FAIL"] == 1 and batch["counts"]["PENDING"] == 7
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
                page = browser.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(url)
                page.get_by_role("link", name="评测中心").click()
                rows = page.locator("tbody tr")
                expect(rows).to_have_count(8)
                expect(page.locator(".eval-metrics")).to_contain_text("0 / 0")
                for label, value in [
                    ("版本", "abcd123"),
                    ("模型", "fake"),
                    ("技能", "off"),
                    ("题目", "DEV-001"),
                    ("结果", "FAIL"),
                ]:
                    page.get_by_label(label, exact=False).first.select_option(value)
                expect(rows).to_have_count(1)
                page.get_by_text("查看证据").click()
                expect(page.locator(".eval-proof")).to_contain_text("run_abcdef12")
                expect(page.locator(".eval-proof")).to_contain_text("可见测试")
                page.set_viewport_size({"width": 390, "height": 844})
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= window.innerWidth"
                )
                page.get_by_text("刷新记录").click()
                expect(rows).to_have_count(1)
                assert not errors, errors
                browser.close()
                print("Batch filters, evidence and narrow layout passed")
        finally:
            server.terminate()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp).resolve())
