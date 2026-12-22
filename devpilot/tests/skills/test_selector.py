from collections import Counter
from pathlib import Path

from devpilot.application.bootstrap import register_all_tools
from devpilot.domain.task import DevelopmentTask
from devpilot.skills.loader import SkillLoader
from devpilot.skills.models import SkillOptions
from devpilot.skills.registry import SkillRegistry
from devpilot.skills.selector import select
from devpilot.tools.registry import ToolRegistry


def test_routing():
    tools = ToolRegistry()
    register_all_tools(tools)
    catalog = SkillRegistry(SkillLoader().discover(), tools.names)
    repeated = DevelopmentTask(
        id="X", title="Review", description="FIX fix Fix " * 50, acceptance_criteria=["X"]
    )
    decision = select(repeated, SkillOptions(mode="auto"), catalog)
    assert decision.name is None and decision.score == 1
    counts = Counter()
    for row in Path(__file__).with_name("routing.tsv").read_text(encoding="utf8").splitlines():
        split, label, title = row.split("\t")
        task = DevelopmentTask(id="X", title=title, description="", acceptance_criteria=["X"])
        selected = select(task, SkillOptions(mode="auto"), catalog).name or "none"
        counts[split, label, selected] += 1
        if split == "train":
            assert selected == label, title
    print(counts)
    assert sum(counts.values()) == 40
    assert all(truth == actual or actual == "none" for _, truth, actual in counts)
