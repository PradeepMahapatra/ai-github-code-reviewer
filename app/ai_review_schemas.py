from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"


class Category(str, Enum):
    SECURITY = "SECURITY"
    BUG = "BUG"
    PERFORMANCE = "PERFORMANCE"
    MAINTAINABILITY = "MAINTAINABILITY"
    QUALITY = "QUALITY"


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    severity: Severity
    category: Category
    file: str = Field(min_length=1)
    line: int | None = Field(default=None, gt=0)
    problem: str = Field(min_length=1)
    recommendation: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)

    @field_validator("file", "problem", "recommendation")
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class ReviewResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    findings: list[Finding]


class CandidateVerdict(BaseModel):
    """The LLM's triage of one Semgrep candidate, referenced by its prompt id."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: int = Field(ge=0)
    is_true_positive: bool
    reason: str = Field(min_length=1)
    # Fix written for this code (its framework and libraries); replaces the rule's generic advice.
    recommendation: str | None = None

    @field_validator("reason", "recommendation")
    @classmethod
    def reject_blank_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank")
        return value


class HybridReviewResult(BaseModel):
    """LLM output in hybrid mode: Semgrep triage plus findings Semgrep missed."""

    model_config = ConfigDict(extra="forbid", strict=True)

    triage: list[CandidateVerdict]
    findings: list[Finding]


class TriageDecision(BaseModel):
    """How the LLM judged one Semgrep candidate in hybrid mode."""

    model_config = ConfigDict(frozen=True)

    rule_id: str
    finding: Finding
    # None when the LLM gave no verdict; the candidate is then kept.
    is_true_positive: bool | None
    reason: str | None


class ReviewOutcome(BaseModel):
    """Pipeline result: final findings plus hybrid-mode triage decisions."""

    model_config = ConfigDict(frozen=True)

    findings: list[Finding]
    triage: list[TriageDecision] = []
