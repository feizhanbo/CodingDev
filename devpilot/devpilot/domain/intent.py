"""Contracts for intake only. Execution decisions have a separate protocol."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
ReadIntent = Literal["explain", "review", "diagnose"]
WriteIntent = Literal["feature", "bugfix", "optimize", "test"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class TaskDraft(Contract):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=12000)
    acceptance_criteria: list[Line] = Field(min_length=1, max_length=30)
    constraints: list[Line] = Field(default_factory=list, max_length=12)
    assumptions: list[Line] = Field(default_factory=list, max_length=12)


class IntentResult(Contract):
    intent: ReadIntent | WriteIntent | Literal["unclear", "unsupported"]
    goal: Line
    questions: list[Line] = Field(default_factory=list, max_length=3)
    draft: TaskDraft | None = None

    @model_validator(mode="after")
    def validate_route(self):
        if self.intent == "unclear" and not self.questions:
            raise ValueError("Missing clarification")
        if self.intent == "unsupported" and self.questions:
            raise ValueError("Unsupported requests cannot be clarified")
        ready = self.intent in {"feature", "bugfix", "optimize", "test"} and not self.questions
        if ready != bool(self.draft):
            raise ValueError("Only actionable changes require a draft")
        return self


class Citation(Contract):
    path: Line
    line: int = Field(ge=1)


class Answer(Contract):
    answer: str = Field(min_length=1, max_length=6000)
    citations: list[Citation] = Field(max_length=10)
