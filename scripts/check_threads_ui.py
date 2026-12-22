"""Optional headless browser regression. Uses a local scripted provider only.

Run with Python Playwright installed and CHROMIUM pointing at the test binary.
DevPilot and uvicorn run from the project's own virtual environment.
"""

import json
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PYTHON = (
    ROOT
    / "devpilot/.venv"
    / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
)

START = """
from check_thread_workers import Model,ThreadingHTTPServer,threading
from devpilot.web.server import create_app
from devpilot.settings import Settings
import sys,uvicorn,json
from pathlib import Path
registry=Path(sys.argv[2]).parent/"projects.json"
registry.write_text(json.dumps([{"name":"Inventory","root":"inventory","test_python":sys.executable}]))
server=ThreadingHTTPServer(("127.0.0.1",0),Model)
server.counts={}
server.exercise_repair=True
threading.Thread(target=server.serve_forever,daemon=True).start()
settings=Settings(projects_file=str(registry),_env_file=None,api_key="offline",base_url=f"http://127.0.0.1:{server.server_port}",
    model="offline",llm_backend="openai",nl_enabled=True,base_repo=sys.argv[2],
    workspace_root=sys.argv[3],runs_root=sys.argv[4],test_python=sys.executable,
    max_llm_requests=10,worker_slots=2)
uvicorn.run(create_app(settings),host="127.0.0.1",port=int(sys.argv[1]),log_level="warning")
"""


def test_browser(tmp):
    project = tmp / "source"
    project.mkdir()
    inventory = tmp / "inventory"
    inventory.mkdir()
    (inventory / "values.py").write_text("x=2\n")
    (inventory / "test_values.py").write_text("def test_two(): assert 2\n")
    (project / "values.py").write_text("x=1\n")
    (project / "test_values.py").write_text("def test_one(): assert 1\n")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with subprocess.Popen(
        [PYTHON, "-c", START, str(port), project, tmp / "ws", tmp / "runs"],
        cwd=ROOT / "scripts",
    ) as server:
        try:
            for _ in range(100):
                try:
                    with urlopen(url + "/api/environment", timeout=1) as res:
                        assert res.status == 200
                    break
                except OSError:
                    time.sleep(0.2)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM"))
                page = browser.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(url)
                page.get_by_label("新任务技能").select_option("bug-fix")
                page.get_by_role("button", name="流程自检：计算器修复").click()
                replay = page.get_by_role("button", name="历史回放")
                expect(replay).to_be_visible(timeout=80000)
                expect(page.locator("summary").filter(has_text="运行技能")).to_contain_text(
                    "bug-fix"
                )
                timeline = page.locator(".timeline")
                expect(timeline.locator(".event.bad").first).to_be_visible()
                page.get_by_role("button", name="只看异常").click()
                expect(timeline.locator(".event:not(.bad)")).to_have_count(0)
                expect(timeline.locator(".event.bad").first).to_be_visible()
                page.get_by_role("button", name="显示全部").click()
                replay.click()
                page.locator(".replay").get_by_text("暂停", exact=True).click()
                page.get_by_label("回放速度").select_option("4")
                page.locator(".replay").get_by_text("继续", exact=True).click()
                page.locator(".replay").get_by_text("查看全部", exact=True).click()
                expect(timeline.locator(".event:not(.bad)").first).to_be_visible()
                page.goto(url)
                panel = page.locator(".conversation")
                panel.get_by_label("会话项目").select_option(label="Inventory")
                panel.get_by_text("检查项目", exact=True).click()
                expect(panel.get_by_text("项目检查通过")).to_be_visible()
                panel.get_by_label("自然语言需求").fill("sample_abc012")
                panel.get_by_text("发送需求", exact=True).click()
                expect(panel.get_by_label("标题", exact=True)).to_have_value(
                    "sample_abc012"
                )
                panel.get_by_text("确认并启动研发").click()
                check = panel.get_by_role("checkbox")
                expect(check).to_be_visible(timeout=80000)
                timeline = page.locator(".timeline")
                expect(timeline).to_contain_text("写入前需要文件计划")
                expect(timeline).to_contain_text("已拦下提前写入或交付")
                expect(timeline).to_contain_text("核对断言期望值和实际值")
                expect(timeline).to_contain_text("已跳过重复失败的操作")
                progress = page.locator(".file-plan")
                expect(progress.locator("summary")).to_contain_text("已写入 2/2")
                expect(progress.locator("summary")).to_contain_text("完整测试通过")
                progress.locator("summary").click()
                expect(progress).to_contain_text("tests/test_sample_abc012.py")
                expect(progress).to_contain_text("依赖步骤 1")
                page.set_viewport_size({"width": 390, "height": 844})
                panel.get_by_label("第 1 条核验记录").fill("复测样例已通过")
                check.check()
                panel.get_by_text("接受版本并继续").click()
                expect(panel.get_by_text("可以继续开发", exact=False)).to_be_visible()
                page.close()
                page = browser.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(url)
                panel = page.locator(".conversation")
                panel.get_by_label("搜索会话").fill("sample_abc")
                select = panel.get_by_label("历史会话")
                expect(select.locator("option")).to_have_count(1)
                panel.get_by_label("会话项目").select_option(label="Inventory")
                expect(select.locator("option")).to_have_count(2)
                select.select_option(index=1)
                expect(panel.get_by_text("可以继续开发", exact=False)).to_be_visible()
                page.reload()
                expect(
                    panel.get_by_label("会话项目").locator("option:checked")
                ).to_have_text("Inventory")
                expect(panel.get_by_text("可以继续开发", exact=False)).to_be_visible()
                panel.locator("summary").first.click()
                expect(panel.get_by_text("核验记录 · 复测样例已通过")).to_be_visible()
                with page.expect_download() as download:
                    panel.get_by_text("累计补丁").click()
                assert "sample_abc012" in download.value.path().read_text()
                with page.expect_download() as archive:
                    panel.get_by_text("交付包 ZIP").click()
                with ZipFile(archive.value.path()) as bundle:
                    manifest = json.loads(bundle.read("manifest.json"))
                    assert manifest["accepted"]["criterion_notes"] == ["复测样例已通过"]
                    assert manifest["coverage"][0]["human_checked"]
                panel.get_by_label("自然语言需求").fill("sample_123abc")
                panel.get_by_text("发送需求", exact=True).click()
                expect(panel.get_by_label("标题", exact=True)).to_have_value(
                    "sample_123abc"
                )
                assert not errors, errors
                browser.close()
                print("UI continuation and patch download passed")
        finally:
            server.terminate()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        test_browser(Path(tmp))
