"""Offline browser exercise, single slot, two isolated contexts and a loopback provider."""

import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen

from check_threads_ui import START
from playwright.sync_api import expect, sync_playwright


def check(folder):
    root = Path.cwd()
    for name in ("source", "inventory"):
        path = folder / name
        path.mkdir()
        (path / "values.py").write_text("x=1\n")
        (path / "test_values.py").write_text("def test_x(): assert True\n")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    start = START.replace("worker_slots=2", "worker_slots=1")
    with subprocess.Popen(
        [
            root / "devpilot/.venv/bin/python",
            "-c",
            start,
            str(port),
            folder / "source",
            folder / "ws",
            folder / "runs",
        ],
        cwd=root / "scripts",
    ) as server:
        try:
            for _ in range(120):
                try:
                    with urlopen(url + "/api/environment", timeout=1):
                        break
                except OSError:
                    time.sleep(0.2)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM"))
                a, b = browser.new_page(), browser.new_page()
                for page, name in [(a, "sample_aaa111"), (b, "sample_bbb222")]:
                    page.goto(url)
                    panel = page.locator(".conversation")
                    panel.get_by_label("自然语言需求").fill(name)
                    send = panel.get_by_text("发送需求", exact=True)
                    if page == a:
                        page.context.set_offline(True)
                        with page.expect_event(
                            "requestfailed", predicate=lambda r: r.method == "POST"
                        ):
                            send.click()
                        page.context.set_offline(False)
                    send.click()
                    expect(panel.get_by_label("标题", exact=True)).to_have_value(name)
                a.get_by_text("确认并启动研发", exact=True).click()
                # Click completion alone does not establish which window obtained the slot.
                expect(a.get_by_text("停止开发", exact=True)).to_be_visible(timeout=15000)
                b.get_by_text("确认并启动研发", exact=True).click()
                b.get_by_text("取消排队", exact=True).click(timeout=15000)
                b.on("dialog", lambda d: d.accept())
                b.get_by_text("未采纳，继续对话", exact=True).click()
                expect(b.get_by_text("可以继续开发", exact=False)).to_be_visible()
                a.close()
                fresh = browser.new_page()
                fresh.goto(url)
                select = fresh.get_by_label("历史会话")
                expect(select.locator("option")).to_have_count(3)
                choice = select.locator("option").filter(has_text="sample_aaa111")
                select.select_option(value=choice.get_attribute("value"))
                fresh.get_by_text("查看关联任务与差异", exact=True).click()
                expect(fresh.locator(".conversation").get_by_role("checkbox")).to_be_visible(
                    timeout=120000
                )
                api = url + "/api/conversations"
                with urlopen(api, timeout=5) as r:
                    rows = json.load(r)
                assert len(rows) == 2
                for row in rows:
                    with urlopen(api + "/" + row["id"], timeout=5) as r:
                        c = json.load(r)
                    assert c["head"] == c["initial"]
                    assert [m["content"] for m in c["messages"] if m["role"] == "user"] == [
                        c["title"]
                    ]
                    if c["title"] == "sample_bbb222":
                        assert c["history"][0]["status"] == "cancelled"
                    else:
                        assert c["title"] == "sample_aaa111" and c["job_id"]
                browser.close()
                print("Offline retry, two contexts, cancel and recovery passed")
        finally:
            server.terminate()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp))
