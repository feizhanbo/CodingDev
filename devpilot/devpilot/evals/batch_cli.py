"""Offline by default. Real provider traffic requires explicit per-batch limits."""

import asyncio
import json
from pathlib import Path

import typer

from devpilot.evals.batches import (
    SUITES,
    Limits,
    catalog,
    execute,
    location,
    make_plan,
    read,
    report,
    run_sample,
)
from devpilot.settings import Settings
from devpilot.storage import LockBusy

app = typer.Typer(help="Freeze, run and inspect evaluation batches")


@app.command()
def dataset():
    """Print the pinned catalog including held-out dynamic development requirements."""
    from devpilot.evals.batches import digest

    data = catalog()
    typer.echo(json.dumps(dict(sha256=digest(data), catalog=data), ensure_ascii=False, indent=2))


@app.command()
def show(name: str, env_file: str = ".env"):
    """Rebuild the same report as the workbench without making model calls."""
    try:
        state = read(location(Settings(_env_file=env_file).runs_root, name))
        typer.echo(json.dumps(report(state), ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise typer.BadParameter("Missing or invalid batch") from exc


@app.command()
def run(
    name: str,
    revision: str,
    suite: str = "smoke",
    repeats: int = 1,
    resume: bool = False,
    live: bool = False,
    limit: int | None = None,
    requests: int = 0,
    tokens: int = 0,
    micro_usd: int = 0,
    seconds: int = 0,
    input_rate: float = 0,
    output_rate: float = 0,
    env_file: str = ".env",
    test_python: Path | None = None,
):
    """Run smoke, benchmark, intent or preflight. Prices in USD per million tokens."""
    if suite not in SUITES or live != (suite != "smoke") or (limit is not None and limit < 1):
        raise typer.BadParameter("Check suite, --live and --limit")
    opts = {"test_python": str(test_python)} if test_python else {}
    if not live:
        opts.update(model="fake", api_key="", skill_mode="off", skill_name=None)
    cfg = Settings(_env_file=env_file, **opts)
    if live and not cfg.api_key:
        raise typer.BadParameter("Missing provider credentials")
    try:
        limits = (
            Limits(requests, tokens, micro_usd, seconds, input_rate, output_rate) if live else None
        )
        plan = make_plan(cfg, suite, revision, limits, repeats)
        result = asyncio.run(execute(cfg, plan, name, run_sample, resume=resume, limit=limit))
    except (OSError, LockBusy, ValueError, KeyError, TypeError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
    if result["stop"] or result["counts"]["ERROR"] or result["counts"]["FAIL"]:
        raise typer.Exit(1)
