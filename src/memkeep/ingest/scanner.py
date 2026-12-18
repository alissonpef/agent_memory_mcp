"""Scan rounds over the agent roots: full scans (startup, poll, ``rescan``) and targeted scans
for the paths the watcher reported. Unchanged files cost one ``stat`` plus one row lookup."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from pathlib import Path

from memkeep.ingest.pipeline import IngestPipeline, IngestStats
from memkeep.models.canonical import Agent
from memkeep.paths import AgentRoots

log = logging.getLogger(__name__)


def _key(path: Path | str) -> str:
    return str(Path(path).resolve()).casefold()


class Scanner:
    def __init__(self, pipeline: IngestPipeline, roots: AgentRoots) -> None:
        self.pipeline = pipeline
        self.roots = roots

    def watch_dirs(self) -> list[Path]:
        return [p for paths in self.roots.roots.values() for p in paths]

    def agent_for(self, path: Path | str) -> Agent | None:
        key = _key(path)
        for agent, paths in self.roots.roots.items():
            if any(key.startswith(_key(r) + _sep(key)) or key == _key(r) for r in paths):
                return agent
        return None

    def scan(self, *, full: bool = False, agent: Agent | None = None) -> IngestStats:
        roots = self.roots
        if agent is not None:
            roots = AgentRoots(roots={agent: self.roots.roots.get(agent, [])})
        return self.pipeline.ingest_all(roots, full=full)

    def scan_paths(self, paths: Iterable[Path | str]) -> IngestStats:
        """Ingest only the discovered files among ``paths`` (watcher events)."""
        t0 = time.perf_counter()
        wanted = {_key(p) for p in paths}
        agents = {a for a in (self.agent_for(p) for p in wanted) if a is not None}
        total = IngestStats()
        if not agents:
            return total
        sub = AgentRoots(roots={a: self.roots.roots[a] for a in agents})
        for parser, src in self.pipeline.discover(sub):
            if _key(src.path) in wanted:
                total.add(self.pipeline.ingest_file(parser, src))
        if total.files_ingested:
            self.pipeline.finish()
        total.duration_s = time.perf_counter() - t0
        return total


def _sep(key: str) -> str:
    return "\\" if "\\" in key else "/"
