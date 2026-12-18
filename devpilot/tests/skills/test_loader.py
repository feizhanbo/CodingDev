import pytest

from devpilot.skills.loader import SkillLoader
from devpilot.skills.registry import SkillRegistry


@pytest.fixture
def resource(tmp_path):
    path = tmp_path / "bug-fix" / "SKILL.md"
    path.parent.mkdir()
    path.write_bytes((SkillLoader().root / "bug-fix" / "SKILL.md").read_bytes())
    return path


@pytest.mark.parametrize("bad", ["name: again", "other: 1", "k: &a hi", "x: !!str a", "x: {a: b}"])
def test_invalid_header(resource, bad):
    resource.write_bytes(
        resource.read_bytes().replace(b"schema_version", bad.encode() + b"\nschema_version")
    )
    with pytest.raises(ValueError):
        SkillLoader(resource.parent.parent).discover()


def test_lazy_and_atomic(resource):
    loader = SkillLoader(resource.parent.parent)
    (meta,) = loader.discover()
    valid = SkillRegistry([meta], meta.allowed_tools)
    for items, tools in (([meta], []), ([meta, meta], meta.allowed_tools)):
        with pytest.raises(ValueError):
            SkillRegistry(items, tools)
    assert valid.get(meta.name) == meta
    resource.write_bytes(resource.read_bytes() + b"\xff")
    assert loader.discover() == (meta,)
    with pytest.raises(ValueError):
        loader.load(meta)


def test_link(resource, tmp_path):
    path = resource.rename(tmp_path / "elsewhere")
    try:
        resource.symlink_to(path)
    except OSError:
        pytest.skip("No local symlink privilege")
    with pytest.raises(ValueError):
        SkillLoader(tmp_path).discover()
