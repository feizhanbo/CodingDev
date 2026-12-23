"""Calibrate S5 dynamic checks on isolated baselines without calling a model."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from xml.etree import ElementTree

from devpilot.evals.batches import catalog
from devpilot.evals.benchmark import apply_dataset_patch, packaged_baseline, prepare_task
from devpilot.security import process_environment
from devpilot.verification.evidence import candidate_digest

CUSTOMER = """
from app.models.order import Order

def test_customer(seeded_client,session_factory):
    client,ids=seeded_client
    a,b=ids["customers"]["alice"],ids["customers"]["bob"]
    with session_factory() as db:
        db.add_all([Order(customer_id=cid,status="pending",total_amount=n)
                    for n,cid in enumerate([a,b,a,b])])
        db.commit()
    for query,totals in [("",[0,1,2,3]),(f"customer_id={a}",[0,2]),
                         (f"customer_id={b}&skip=1&limit=1",[3]),("customer_id=999999",[])]:
        reply=client.get("/orders?"+query)
        assert reply.status_code==200
        assert [row["total_amount"] for row in reply.json()]==totals
"""

CANCEL = """
import pytest
from app.models.order import Order

@pytest.mark.parametrize("status", ["paid", "pending", "shipped", "completed"])
def test_cancel(seeded_client, session_factory, status):
    client,ids=seeded_client
    with session_factory() as db:
        order=Order(customer_id=ids["customers"]["alice"],status=status,total_amount=45)
        db.add(order)
        db.commit()
        oid=order.id
    legal=status in ("paid","pending")
    response=client.post(f"/orders/{oid}/cancel")
    assert response.status_code==(200 if legal else 409)
    with session_factory() as db:
        saved=db.get(Order,oid)
        assert saved.status==("cancelled" if legal else status)
        assert saved.total_amount==45
"""


def control(project, index):
    path = project / "app/api/orders.py"
    original = path.read_text()
    if index == 1:
        params = "min_amount: float | None = None, max_amount: float | None = None"
        body = """if min_amount is not None and max_amount is not None and min_amount > max_amount:
        raise HTTPException(status_code=400)
    if min_amount is not None:
        q=q.filter(Order.total_amount>=min_amount)
    if max_amount is not None:
        q=q.filter(Order.total_amount<=max_amount)"""
    else:
        params = "customer_id: int | None = None"
        body = """if customer_id is not None:
        q=q.filter(Order.customer_id==customer_id)"""
    original = original.replace("def get_orders(skip:", f"def get_orders({params}, skip:")
    original = original.replace(
        "return OrderService.get_orders(db, skip=skip, limit=limit)",
        "from app.models.order import Order\n    q=db.query(Order)\n    "
        + body
        + "\n    return q.order_by(Order.id).offset(skip).limit(limit).all()",
    )
    path.write_text(original)


def check(project, case, target, negative):
    shutil.copytree(project, target, ignore=shutil.ignore_patterns(".git"))
    (target / "tests/test_gate.py").write_text(case, encoding="utf8")
    report = target / "check.xml"
    python = Path.cwd() / "shopflow-order-service/.venv/bin/python"
    run = subprocess.run(
        [
            python,
            "-m",
            "pytest",
            "-q",
            "tests/test_gate.py",
            "-k",
            "not test_1000_item_latency",
            "--junitxml",
            report,
        ],
        cwd=target,
        env=dict(process_environment(), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"),
        capture_output=True,
        text=True,
        timeout=120,
    )
    if not report.is_file():
        raise RuntimeError(run.stdout[-900:])
    tests = ElementTree.parse(report).findall(".//testcase")
    failed = [t.find("failure") for t in tests if t.find("failure") is not None]
    if (
        not tests
        or run.returncode != int(negative)
        or bool(failed) != negative
        or any(t.find("error") is not None or t.find("skipped") is not None for t in tests)
        or any("assert" not in f.get("message", "").lower() for f in failed)
    ):
        raise RuntimeError(run.stdout[-1500:])
    return dict(total=len(tests), failed=len(failed))


def main():
    results = []
    for i, (name, _) in enumerate(catalog()["dynamic"], 1):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            project = root / "source"
            issue = {3: "DEV-007", 4: "DEV-005", 5: "DEV-002"}.get(i)
            if issue:
                prepare_task(packaged_baseline(), project, issue)
            else:
                shutil.copytree(packaged_baseline(), project)
            if i == 5:
                # The actual development task starts on correct production code.
                # Only its independent mutation check uses the faulty variant.
                case = CANCEL
            elif issue:
                folder = packaged_baseline().parents[1] / "hidden_tests" / issue
                case = next(folder.glob("test_*.py")).read_text()
            elif i == 1:
                case = Path("scripts/intake_checks/amount_cases.py").read_text()
            else:
                case = CUSTOMER
            before = candidate_digest(project)
            negative = check(project, case, root / "negative", True)
            if issue:
                apply_dataset_patch(project, issue, "reference")
            else:
                control(project, i)
            positive = check(project, case, root / "positive", False)
            results.append(
                dict(
                    task=name,
                    initial=candidate_digest(packaged_baseline()) if i == 5 else before,
                    negative=negative,
                    positive=positive,
                )
            )
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
