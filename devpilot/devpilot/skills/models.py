"""Typed values shared between skill discovery and the runtime."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SkillMeta(Frozen):
    schema_version: Literal[1]
    name: str = Field(pattern=r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$", max_length=64)
    version: str = Field(pattern=r"^(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}$")
    description: str = Field(min_length=1, max_length=512)
    triggers: tuple[str, ...] = Field(min_length=1, max_length=20)
    allowed_tools: tuple[str, ...] = Field(min_length=1)
    required_tools: tuple[str, ...] = Field(min_length=1)

    @field_validator("schema_version", mode="before")
    @classmethod
    def integer(cls, v):
        if type(v) is not int:
            raise ValueError("schema_version must be an integer")
        return v

    @model_validator(mode="after")
    def validate_lists(self):
        for values in (self.triggers, self.allowed_tools, self.required_tools):
            if len(set(values)) != len(values) or any(
                not x.strip() or x != x.strip() for x in values
            ):
                raise ValueError("Expected distinct nonempty values")
        if not self.description.strip() or any(len(x) > 48 for x in self.triggers):
            raise ValueError("Invalid description or trigger")
        if not set(self.required_tools) <= set(self.allowed_tools):
            raise ValueError("Required tools must be allowed")
        return self


@dataclass(frozen=True)
class SkillDocument:
    meta: SkillMeta
    sections: tuple[tuple[str, str], ...]
    digest: str


class SkillOptions(Frozen):
    mode: Literal["off", "manual", "auto"] = "off"
    name: str | None = Field(default=None, max_length=64, pattern=r"^[a-z][a-z0-9-]*$")

    @model_validator(mode="after")
    def validate_mode(self):
        if (self.mode == "manual") != bool(self.name):
            raise ValueError("Only manual mode requires a skill name")
        return self


class Selection(Frozen):
    name: str | None = None
    reason: str
    score: int = 0


class SkillBinding(Frozen):
    options: SkillOptions
    selection: Selection
    source: str = "builtin"
    schema_version: Literal[1] = 1
    selector_version: Literal[1] = 1
    policy_version: Literal[1] = 1
    version: str | None = None
    content_sha256: str | None = None
    catalog_sha256: str | None = None
    effective_tools: tuple[str, ...]
    max_chars: int

    @property
    def binding_sha256(self):
        from .registry import digest

        return digest(self.model_dump(exclude={"catalog_sha256"}))


class SkillRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    binding: SkillBinding
    binding_sha256: str
    injections: int = Field(default=0, ge=0)
    characters: int = Field(default=0, ge=0)
    denials: int = Field(default=0, ge=0)
    reductions: int = Field(default=0, ge=0)


@dataclass(frozen=True)
class SkillSession:
    binding: SkillBinding
    document: SkillDocument | None


@dataclass(frozen=True)
class SkillBlock:
    text: str
    reduced: bool
