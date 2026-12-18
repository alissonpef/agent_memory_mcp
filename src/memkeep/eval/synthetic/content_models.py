"""Static content for the synthetic dataset generator (repos, vocabulary, decision chains).

Everything here is fictional. Kept apart from gen_synthetic.py so the generator logic stays
readable. Each decision chain item: (title, statement, rationale) per language.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DecisionItem:
    option: str
    title_pt: str
    title_en: str
    rationale_pt: str
    rationale_en: str


@dataclass(frozen=True)
class Chain:
    topic: str
    desc_pt: str  # e.g. "banco vetorial"
    desc_en: str
    items: tuple[DecisionItem, ...]
    branch: str | None = None
    retracted: bool = False


@dataclass(frozen=True)
class RepoSpec:
    name: str
    prefix: str
    stack: str
    branches: tuple[str, ...]
    files: tuple[str, ...]
    commands: tuple[str, ...]
    idents: tuple[str, ...]
    tasks: tuple[tuple[str, str], ...]
    behaviors: tuple[tuple[str, str, str], ...]  # (ident, pt, en)
    chains: tuple[Chain, ...] = field(default_factory=tuple)
    lang: str = "python"


def D(option: str, tpt: str, ten: str, rpt: str, ren: str) -> DecisionItem:
    return DecisionItem(option, tpt, ten, rpt, ren)
