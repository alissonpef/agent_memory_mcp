"""Technical decisions with lifecycle (PRD section 5.5)."""

from __future__ import annotations

import re
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from memkeep.models.canonical import Agent
from memkeep.models.guards import RedactedText

DecisionStatus = Literal["active", "superseded", "retracted", "pending_review"]
Relation = Literal["supersedes", "duplicates", "conflicts", "refines", "unrelated"]

TOPIC_PATTERN = r"^[a-z0-9][a-z0-9\-]{1,62}$"
MIN_TOPIC_LEN = 2


def normalize_quote(text: str) -> str:
    """Normalization used for the evidence substring check: casefold + collapsed whitespace."""
    return re.sub(r"\s+", " ", text.casefold()).strip()


def quote_in_text(quote: str, text: str) -> bool:
    q = normalize_quote(quote)
    return bool(q) and q in normalize_quote(text)


def slugify_topic(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", raw.casefold()).strip("-")
    slug = slug[:63].rstrip("-")
    if len(slug) < MIN_TOPIC_LEN:
        slug = (slug + "-topic")[:63]
    return slug


class Evidence(BaseModel):
    message_id: str
    session_id: str
    agent: Agent
    ts: AwareDatetime
    quote: str = Field(max_length=300)


class Decision(BaseModel):
    decision_id: str
    repo_id: str
    branch: str | None = None
    topic: str = Field(pattern=TOPIC_PATTERN)
    title: str = Field(max_length=120)
    statement: RedactedText
    rationale: RedactedText | None = None
    alternatives_rejected: list[str] = Field(default_factory=list)
    status: DecisionStatus = "active"
    supersedes: list[str] = Field(default_factory=list)
    superseded_by: str | None = None
    valid_from: AwareDatetime
    valid_to: AwareDatetime | None = None
    confidence: float = Field(ge=0, le=1)
    created_by: str
    evidence: list[Evidence] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_invariants(self) -> Self:
        if self.status == "superseded" and (self.superseded_by is None or self.valid_to is None):
            raise ValueError("superseded decision requires superseded_by and valid_to")
        if self.status == "active" and (
            self.superseded_by is not None or self.valid_to is not None
        ):
            raise ValueError("active decision cannot have superseded_by or valid_to")
        if self.decision_id in self.supersedes:
            raise ValueError("a decision cannot supersede itself")
        return self


class DecisionCandidate(BaseModel):
    """Structured LLM output of the extraction step."""

    topic: str
    title: str = Field(max_length=120)
    statement: str
    rationale: str | None = None
    alternatives_rejected: list[str] = Field(default_factory=list)
    branch_scoped: bool = False
    evidence_message_ids: list[str] = Field(min_length=1)
    evidence_quotes: list[str] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)

    @field_validator("title")
    @classmethod
    def _strip_title(cls, v: str) -> str:
        return v.strip()


class RelationJudgement(BaseModel):
    """Structured LLM output of the relation judgement step."""

    candidate_title: str
    existing_decision_id: str | None
    relation: Relation
    justification_quote: str = Field(max_length=300)
    confidence: float = Field(ge=0, le=1)


class SupersedeCheck(BaseModel):
    """Second, narrow question asked only when the judge says `supersedes`: do the two decisions
    really pick different options for the same subject? (7B models confuse a restatement or a
    neighbouring topic with a replacement.)"""

    old_choice: str = Field(max_length=200)
    new_choice: str = Field(max_length=200)
    same_subject: bool
    same_choice: bool


class DecisionLink(BaseModel):
    src_decision_id: str
    dst_decision_id: str
    relation: Literal["supersedes", "duplicates", "conflicts", "refines"]
    confidence: float = Field(ge=0, le=1)
    created_by: str
    created_at: AwareDatetime
