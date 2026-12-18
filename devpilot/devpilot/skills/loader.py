"""Load only direct children of the installed, trusted skill directory."""

import hashlib
import re
from importlib.resources import files
from pathlib import Path

import yaml

from .models import SkillDocument, SkillMeta

PHASES = {"common", "understanding", "exploring", "planning", "implementing", "repair", "verifying"}


def parse_header(data: bytes) -> SkillMeta:
    try:
        text = data.decode("utf-8")
        if any(
            isinstance(t, (yaml.tokens.AnchorToken, yaml.tokens.AliasToken, yaml.tokens.TagToken))
            for t in yaml.scan(text)
        ):
            raise ValueError("Unsupported YAML feature")
        node = yaml.compose(text, Loader=yaml.SafeLoader)
        if not isinstance(node, yaml.MappingNode):
            raise ValueError("Expected a mapping")
        keys = set()
        for k, v in node.value:
            if not isinstance(k, yaml.ScalarNode) or k.value in keys:
                raise ValueError("Duplicate or invalid key")
            keys.add(k.value)
            if isinstance(v, yaml.MappingNode) or (
                isinstance(v, yaml.SequenceNode)
                and any(not isinstance(x, yaml.ScalarNode) for x in v.value)
            ):
                raise ValueError("Nested metadata")
        return SkillMeta.model_validate(yaml.safe_load(text))
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid SKILL.md metadata") from exc


def read_resource(path: Path, *, body: bool):
    if path.is_symlink() or path.is_junction() or not path.is_file() or path.stat().st_size > 32768:
        raise ValueError("Invalid skill resource")
    with path.open("rb") as stream:
        raw = stream.readline(4097)
        if raw.rstrip(b"\r\n") != b"---":
            raise ValueError("Missing YAML header")
        header = b""
        while True:
            line = stream.readline(4097)
            if not line or len(raw) + len(line) > 4096:
                raise ValueError("Invalid header size")
            raw += line
            if line.rstrip(b"\r\n") == b"---":
                break
            header += line
        meta = parse_header(header)
        if meta.name != path.parent.name:
            raise ValueError("Skill directory mismatch")
        if not body:
            return meta
        content = stream.read(32769)
    if len(raw) + len(content) > 32768:
        raise ValueError("Skill too large")
    parts = re.split(r"^## ([^\n]+)$", content.decode().replace("\r\n", "\n"), flags=re.M)
    sections = {}
    for name, value in zip(parts[1::2], parts[2::2], strict=True):
        if name not in PHASES or name in sections or not value.strip():
            raise ValueError("Invalid skill section")
        sections[name] = value.strip()
    if parts[0].strip() or "common" not in sections:
        raise ValueError("Missing common section or stray text")
    return SkillDocument(meta, tuple(sections.items()), hashlib.sha256(raw + content).hexdigest())


class SkillLoader:
    def __init__(self, root=None):
        self.root = root or Path(str(files("devpilot.skills"))) / "builtin"

    def discover(self):
        if self.root.is_symlink() or self.root.is_junction():
            raise ValueError("Linked skills root")
        result = []
        for child in sorted(self.root.iterdir()):
            if child.is_symlink() or child.is_junction() or not child.is_dir():
                raise ValueError("Invalid skills directory")
            result.append(read_resource(child / "SKILL.md", body=False))
        if not result:
            raise ValueError("Empty skill catalog")
        return tuple(result)

    def load(self, meta: SkillMeta) -> SkillDocument:
        child = self.root / meta.name
        if any(p.is_symlink() or p.is_junction() for p in (self.root, child)):
            raise ValueError("Linked skill")
        document = read_resource(child / "SKILL.md", body=True)
        if document.meta != meta:
            raise ValueError("Skill metadata changed")
        return document
