"""Workspace navigation with real parsing, local file changes and context limits."""

import json

import pytest

from devpilot.domain.state import DevPilotState, Observation
from devpilot.domain.task import DevelopmentTask
from devpilot.runtime.base import RuntimeConfig
from devpilot.runtime.shared.context import ContextBuilder
from devpilot.tools.registry import ToolRegistry
from devpilot.tools.repo import navigation


@pytest.fixture
def project(tmp_path):
    pkg = tmp_path / "src" / "shop"
    pkg.mkdir(parents=True)
    (pkg / "store.py").write_text("def reserve(): pass\n", encoding="utf-8")
    (pkg / "service.py").write_text(
        "from .store import reserve\nclass Stock:\n"
        "    def lock_units(self):\n        '预留库存 SECRET'\n        reserve()\n",
        encoding="utf-8",
    )
    (tmp_path / "test_api.py").write_text("from shop.service import Stock\n", encoding="utf-8")
    (tmp_path / "noise.py").write_text("raise RuntimeError('never imported')\n", encoding="utf-8")
    return tmp_path


def lookup(root, query, changed=(), failed=(), limit=1800, engine=None):
    engine = engine or navigation.Navigation()
    hints = engine.suggest(str(root), query, set(changed), dict.fromkeys(failed, 0), limit)
    assert sum(len(json.dumps(row)) + 1 for row in hints) <= limit
    return hints


@pytest.mark.parametrize("query", ["预留库存", "lock_units", "Stock", "service.py"])
def test_definition_and_imports(project, query):
    rows = lookup(project, query)
    assert len(rows) == 3
    assert rows[0]["path"] == "src/shop/service.py"
    assert "Stock.lock_units:3" in rows[0]["symbols"]
    assert "SECRET" not in str(rows)
    assert {row["reason"] for row in rows[1:]} == {
        "imports src/shop/service.py",
        "dependency of src/shop/service.py",
    }
    assert [row["path"] for row in rows if row["test"]] == ["test_api.py"]


def test_refresh_and_isolation(project, tmp_path):
    engine = navigation.Navigation()

    def find(root):
        return lookup(root, "Stock", engine=engine)

    assert find(project)
    (project / "src/shop/service.py").write_text("def new_stock_count(): pass\n", encoding="utf-8")
    assert find(project)[0]["symbols"] == ["new_stock_count:1"]
    (project / "src/shop/service.py").unlink()
    assert not find(project)
    other = tmp_path / "other"
    other.mkdir()
    (other / "noise.py").write_text("class Stock: pass", encoding="utf-8")
    assert find(other)[0]["path"] == "noise.py"
    assert lookup(other, "unknown", engine=engine) == []


def test_unsafe_and_broken_sources(project):
    for name in [".env.py", "id_rsa.py", "broken.py", "huge.py", ".git/private.py"]:
        file = project / name
        file.parent.mkdir(exist_ok=True)
        file.write_text("class UnsafeMarker: pass\n", encoding="utf-8")
    (project / "broken.py").write_text("class UnsafeMarker:", encoding="utf-8")
    (project / "huge.py").write_text(
        "class UnsafeMarker: pass\n#" + "x" * navigation.MAX_FILE_BYTES, encoding="utf-8"
    )
    assert not lookup(project, "UnsafeMarker")
    (project / "alias.py").symlink_to(project / ".env.py")
    assert not lookup(project, "UnsafeMarker")


def test_failed_file_preempts_scan_limit(project, monkeypatch):
    monkeypatch.setattr(navigation, "MAX_FILES", 1)
    rows = lookup(project, "Stock", failed=["test_api.py"])
    assert [r["path"] for r in rows] == ["test_api.py"]
    assert not lookup(project, "Stock", limit=80)


def context_fixture():
    builder = ContextBuilder(RuntimeConfig(), ToolRegistry())
    state = DevPilotState(
        run_id="demo",
        phase="understanding",
        task=DevelopmentTask(
            id="CUSTOM-demo", title="Stock", description="库存", acceptance_criteria=[]
        ),
    )
    return builder, state


def test_hints_do_not_displace_primary_context(project):
    builder, state = context_fixture()
    base = builder.build(state, "")
    assert "ShopFlow" not in base[0].content
    assert "Repository navigation" in builder.build(state, str(project))[-2].content
    builder.reserved_chars = builder.max_context_chars - sum(len(m.content) for m in base)
    assert builder.build(state, str(project)) == base


def test_latest_failure_only(project):
    builder, state = context_fixture()
    state.repair_required = True
    state.modified_files = ["noise.py"]
    state.observations.append(
        Observation(
            source="tool",
            step_id=1,
            name="test.run",
            success=False,
            summary="red",
            data={
                "test_failure": {
                    "failed_tests": ["test_api.py::test_lock"],
                    "errors": [{"locations": ["src/shop/store.py:1"]}],
                }
            },
        )
    )
    hints = builder.build(state, str(project))[-2].content
    assert hints.count('"reason": "failed"') == 2
    assert '"reason": "changed"' in hints
    state.observations.append(
        Observation(
            source="tool",
            step_id=2,
            name="test.run",
            success=True,
            summary="green",
        )
    )
    assert '"reason": "failed"' not in builder.build(state, str(project))[-2].content


def test_traceback_promotes_enclosing_method(project):
    path = "src/shop/service.py"
    content = "class Stock:\n" + "".join(f"    def get{i}(self): pass\n" for i in range(8))
    (project / path).write_text(content, encoding="utf-8")
    hints = navigation.Navigation().suggest(str(project), "Stock", set(), {path: 9}, 1800)
    assert hints[0]["symbols"][0] == "Stock.get7:9"


def test_plan_guides_next_lookup(project):
    from devpilot.domain.plan import ImplementationPlan, PlanStep

    builder, state = context_fixture()
    state.task.title = "unrelated"
    state.task.description = ""
    assert not any(
        m.content.startswith("Repository navigation") for m in builder.build(state, str(project))
    )
    state.plan = ImplementationPlan(
        goal="fix",
        steps=[
            PlanStep(id=1, status="completed", description="noise.py"),
            PlanStep(id=2, status="pending", description="adjust reserve"),
        ],
    )
    hints = builder.build(state, str(project))[-2].content
    assert "reserve:1" in hints and "noise.py" not in hints


def test_trace_records_paths_and_reasons_only(project, tmp_path):
    from devpilot.tracing import TraceWriter

    builder, state = context_fixture()
    builder.trace_writer = TraceWriter(str(tmp_path / "runs"))
    builder.build(state, str(project))
    trace = (tmp_path / "runs/demo/trace.jsonl").read_text(encoding="utf-8")
    event = json.loads(trace)
    assert event["event"] == "repository_navigation"
    assert event["data"]["candidates"][0] == {"path": "src/shop/service.py", "reason": "task"}
    assert "SECRET" not in trace and "lock_units" not in trace
