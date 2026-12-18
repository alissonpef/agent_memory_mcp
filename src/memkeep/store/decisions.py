"""Decision persistence: decisions, evidence quotes, and directional links (PRD 5.9)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from typing import Any

from memkeep.store.db import Database
from memkeep.timeutil import to_iso, utcnow

DECISION_COLUMNS = (
    "decision_id",
    "repo_id",
    "branch",
    "topic",
    "title",
    "statement",
    "rationale",
    "alternatives",
    "status",
    "superseded_by",
    "valid_from",
    "valid_to",
    "confidence",
    "created_by",
    "created_at",
)

_INSERT_DECISION_SQL = """INSERT INTO decisions(
    decision_id, repo_id, branch, topic, title, statement, rationale, alternatives,
    status, superseded_by, valid_from, valid_to, confidence, created_by, created_at
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""


class DecisionStore:
    """Decisions, evidence and links. Status transitions keep the schema CHECKs valid."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, decision_id: str) -> sqlite3.Row | None:
        return self.db.query_one("SELECT * FROM decisions WHERE decision_id = ?", (decision_id,))

    def insert(self, row: dict[str, Any], evidence: Sequence[tuple[str, str]]) -> None:
        """``evidence``: ``(message_id, quote)`` pairs (redacted)."""
        values = dict(row)
        values.setdefault("created_at", to_iso(utcnow()))
        if isinstance(values.get("alternatives"), list):
            values["alternatives"] = json.dumps(values["alternatives"], ensure_ascii=False)
        self.db.execute(_INSERT_DECISION_SQL, tuple(values.get(c) for c in DECISION_COLUMNS))
        self.db.executemany(
            "INSERT OR IGNORE INTO decision_evidence(decision_id, message_id, quote) "
            "VALUES (?,?,?)",
            [(row["decision_id"], m, q) for m, q in evidence],
        )

    def supersede(
        self, old_id: str, new_id: str, at: str, created_by: str, confidence: float = 1.0
    ) -> None:
        self.db.execute(
            "UPDATE decisions SET status = 'superseded', superseded_by = ?, valid_to = ?, "
            "embedded_model = NULL WHERE decision_id = ?",
            (new_id, at, old_id),
        )
        self.db.execute(
            "INSERT OR IGNORE INTO decision_links(src_decision_id, dst_decision_id, relation, "
            "confidence, created_by, created_at) VALUES (?,?, 'supersedes', ?,?,?)",
            (new_id, old_id, confidence, created_by, to_iso(utcnow())),
        )

    def list_for_repo(
        self,
        repo_id: str,
        *,
        statuses: Sequence[str] = ("active",),
        branch: str | None = None,
        topic: str | None = None,
        limit: int = 50,
    ) -> list[sqlite3.Row]:
        return self.db.query(
            """SELECT * FROM decisions
               WHERE repo_id = ?
                 AND status IN (SELECT value FROM json_each(?))
                 AND (? IS NULL OR branch = ? OR branch IS NULL)
                 AND (? IS NULL OR topic = ?)
               ORDER BY valid_from DESC, decision_id LIMIT ?""",
            (repo_id, json.dumps(list(statuses)), branch, branch, topic, topic, limit),
        )

    def evidence(self, decision_id: str) -> list[sqlite3.Row]:
        return self.db.query(
            """SELECT e.message_id, e.quote, m.session_id, m.agent, m.ts
               FROM decision_evidence e JOIN messages m ON m.message_id = e.message_id
               WHERE e.decision_id = ? ORDER BY m.ts""",
            (decision_id,),
        )

    def pending_embedding(self, limit: int) -> list[sqlite3.Row]:
        return self.db.query(
            "SELECT * FROM decisions WHERE embedded_model IS NULL ORDER BY decision_rowid LIMIT ?",
            (limit,),
        )
