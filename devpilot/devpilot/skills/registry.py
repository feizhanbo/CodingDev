import hashlib
import json
from types import MappingProxyType


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class SkillRegistry:
    def __init__(self, metadata, tools):
        entries = {}
        for meta in metadata:
            if meta.name in entries or set(meta.allowed_tools) - set(tools):
                raise ValueError(f"Duplicate skill or unknown tool in {meta.name}")
            entries[meta.name] = meta
        self.entries = MappingProxyType(entries)
        self.digest = digest({name: m.model_dump() for name, m in entries.items()})

    def get(self, name):
        if name not in self.entries:
            raise ValueError(f"Unknown skill: {name}")
        return self.entries[name]
