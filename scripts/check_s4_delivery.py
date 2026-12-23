"""Offline two-project patch rehearsal. Run with DevPilot's locked interpreter."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from devpilot.application.projects import Projects
from devpilot.security import process_environment
from devpilot.settings import Settings
from devpilot.verification.evidence import candidate_digest
from devpilot.workspace.versions import Versions

ROOT = Path(__file__).resolve().parents[1]
SHOP = ROOT / "shopflow-order-service"
MORE_REV = "4998a257373f36e91edef7324572ed8df10f39d1"
SHOP_TREE = "65df90a99802bfb9c93c6b4f3facb2c9bcd101d0"

CHECKS = {
    "more-itertools": (
        """def test_feature():
    from more_itertools import matrix_product_rows
    assert list(matrix_product_rows([[1, 2]], iter([[1, 3], [2, 4]]))) == [[5, 11]]
""",
        """def test_fix():
    from more_itertools import matmul, matrix_product_rows
    right = [[1, 3], [2, 4]]
    assert list(matmul([iter([1, 2])], right)) == [(5, 11)]
    assert list(matrix_product_rows([iter([1, 2])], map(iter, right))) == [[5, 11]]
""",
    ),
    SHOP.name: (
        """def test_feature(seeded_client):
    client, _ = seeded_client
    rows = client.get('/products?min_stock=55').json()
    assert [row['name'] for row in rows] == ['Mouse']
""",
        """def test_fix(seeded_client):
    client, _ = seeded_client
    rows = client.get('/products?min_stock=50').json()
    assert sorted(row['stock'] for row in rows) == [50, 100]
    assert client.get('/products?min_stock=-1').status_code == 422
""",
    ),
}


def replace(path, old, new):
    text = path.read_text(encoding="utf8")
    if text.count(old) != 1:
        raise ValueError(f"Unexpected source: {path}")
    path.write_text(text.replace(old, new), encoding="utf8")


def edit(name, root, fix):
    if name == SHOP.name:
        api = root / "app/api/products.py"
        repo = root / "app/repositories/product_repository.py"
        if fix:
            replace(repo, "Product.stock > minimum", "Product.stock >= minimum")
            replace(api, "APIRouter, Depends", "APIRouter, Query, Depends")
            replace(api, "min_stock: int = 0", "min_stock: int = Query(0, ge=0)")
        else:
            replace(api, "def get_products(db:", "def get_products(min_stock: int = 0, db:")
            replace(api, "repo.get_all()", "repo.get_all(min_stock)")
            replace(repo, "get_all(self)", "get_all(self, minimum=0)")
            replace(
                repo,
                "query(Product).all()",
                "query(Product).filter(Product.stock > minimum).all()",
            )
    else:
        more = root / "more_itertools/more.py"
        recipes = root / "more_itertools/recipes.py"
        if fix:
            replace(
                recipes,
                "product(m1, transpose(m2))",
                "product(map(tuple, m1), transpose(m2))",
            )
            replace(
                more,
                "map(list, matmul(left, _matrix_rows(right)))",
                "map(list, matmul(_matrix_rows(left), _matrix_rows(right)))",
            )
        else:
            replace(
                recipes,
                "def matmul(m1, m2):",
                "def _matrix_rows(rows):\n    return tuple(map(tuple, rows))\n\n\n"
                "def matmul(m1, m2):",
            )
            replace(
                more,
                "    _marker,\n    _zip_equal,",
                "    matmul,\n    _matrix_rows,\n    _marker,\n    _zip_equal,",
            )
            replace(more, "__all__ = [", "__all__ = [\n    'matrix_product_rows',")
            with more.open("a", encoding="utf8") as out:
                out.write(
                    "\n\ndef matrix_product_rows(left, right):\n"
                    "    return map(list, matmul(left, _matrix_rows(right)))\n"
                )


def run_tests(python, source, dest, checks="", fail=None):
    shutil.copytree(source, dest)
    args = ["tests"]
    if checks:
        path = "tests/test_s4_acceptance.py"
        (dest / path).write_text(checks, encoding="utf8")
        if fail:
            args = [path]
    result = subprocess.run(
        [python, "-m", "pytest", "-q", "--tb=short", *args],
        cwd=dest,
        env=dict(process_environment(), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1"),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=180,
    )
    if result.returncode != (1 if fail else 0) or (
        fail and f"FAILED {path}::{fail}" not in result.stdout
    ):
        raise RuntimeError(result.stdout[-3000:])
    return result.stdout.strip().splitlines()[-1]


def git(root, *args):
    return subprocess.check_output(
        ["git", *args], cwd=root, env=process_environment(), text=True
    ).strip()


def rehearse(cfg, name, tmp, output):
    versions = Versions(cfg)
    initial = versions.freeze(versions.project)
    expected = {
        SHOP.name: "34e20f913b5d7c0aa4adc35c50d7eb6c163803acf7eaa3e29b831ea8b12bff60",
        "more-itertools": "3a0630ab52c288de380288414dfbb63ca7c057dca8a6f5e13cb010821235d5e5",
    }
    if initial != expected[name]:
        raise ValueError(f"Unexpected filtered baseline for {name}: {initial}")
    source = versions.open(initial)
    feature, fix = CHECKS[name]
    python = cfg.test_python
    results = {
        "initial": initial,
        "baseline": run_tests(python, source, tmp / "baseline"),
    }
    results["feature_red"] = run_tests(python, source, tmp / "red1", feature, "test_feature")
    working = shutil.copytree(source, tmp / "candidate")
    edit(name, working, False)
    first = versions.freeze(working)
    results["first"] = first
    results["feature_green"] = run_tests(python, versions.open(first), tmp / "green1", feature)
    results["fix_red"] = run_tests(python, versions.open(first), tmp / "red2", fix, "test_fix")
    if output:
        (output / f"{name}-first.patch").write_bytes(versions.export(initial, first))
        (output / f"test_{name.replace('-', '_')}.py").write_text(
            feature + "\n" + fix, encoding="utf8"
        )
    edit(name, working, True)
    head = versions.freeze(working)
    results["head"] = head
    for label, base in (("incremental", first), ("cumulative", initial)):
        patch = versions.export(base, head)
        copy = shutil.copytree(versions.open(base), tmp / label)
        subprocess.run(
            ["git", "-c", "core.autocrlf=false", "apply", "--binary", "-"],
            cwd=copy,
            input=patch,
            check=True,
            env=process_environment(),
        )
        actual = candidate_digest(copy)
        if not patch or actual != head:
            raise ValueError("Patch replay mismatch")
        if output:
            (output / f"{name}-{label}.patch").write_bytes(patch)
        results[label] = dict(
            snapshot=actual,
            patch_sha256=hashlib.sha256(patch).hexdigest(),
            tests=run_tests(python, copy, tmp / (label + "-tests"), feature + "\n" + fix),
        )
    results["source_changes"] = versions.compare_project(initial)["changed"]
    if results["source_changes"]:
        raise ValueError("Source changed")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("more", type=Path)
    parser.add_argument("--patches", type=Path)
    parser.add_argument("--shop-python", type=Path, default=SHOP / ".venv/bin/python")
    args = parser.parse_args()
    more = args.more.resolve()
    if (
        git(more, "rev-parse", "HEAD") != MORE_REV
        or git(ROOT, "rev-parse", "HEAD:" + SHOP.name) != SHOP_TREE
    ):
        raise ValueError("Unexpected source revision")
    for project in (SHOP, more):
        if git(project, "status", "--porcelain", "--", "."):
            raise ValueError(f"Dirty input: {project}")
    if args.patches:
        if any(args.patches.resolve().is_relative_to(project) for project in (SHOP, more)):
            raise ValueError("Keep patches outside source trees")
        args.patches.mkdir()
    with tempfile.TemporaryDirectory() as temp:
        tmp = Path(temp)
        registry = tmp / "projects.json"
        registry.write_text(
            json.dumps(
                [
                    dict(
                        name="more-itertools",
                        root=str(more),
                        test_python=sys.executable,
                    )
                ]
            )
        )
        settings = Settings(
            _env_file=None,
            nl_enabled=True,
            projects_file=str(registry),
            base_repo=str(SHOP),
            test_python=str(args.shop_python.absolute()),
            runs_root=str(tmp / "runs"),
            workspace_root=str(tmp / "workspaces"),
        )
        Path(settings.runs_root).mkdir()
        projects = Projects(settings)
        report = dict(more_commit=MORE_REV, shop_tree=SHOP_TREE, python=sys.version, projects={})
        for key, config in projects.configs.items():
            name = projects.names[key]
            check = projects.check(key)
            if check["issues"]:
                raise ValueError(check["issues"])
            report["projects"][name] = dict(
                check=check, **rehearse(config, name, tmp / name, args.patches)
            )
        for project in (SHOP, more):
            if git(project, "status", "--porcelain", "--", "."):
                raise ValueError(f"Working tree changed: {project}")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
