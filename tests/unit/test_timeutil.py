from __future__ import annotations

from datetime import UTC, datetime

from memkeep.timeutil import parse_ts, to_iso


def test_parse_iso_and_epoch() -> None:
    assert parse_ts("2026-11-20T14:03:00Z") == datetime(2026, 11, 20, 14, 3, tzinfo=UTC)
    assert parse_ts("2026-11-20T11:03:00-03:00") == datetime(2026, 11, 20, 14, 3, tzinfo=UTC)
    assert parse_ts(1_763_647_380) == parse_ts(1_763_647_380_000)
    assert to_iso(datetime(2026, 1, 2, 3, 4, 5, 678_900, tzinfo=UTC)) == "2026-01-02T03:04:05.678Z"


def test_parse_ts_rejects_non_scalar_values() -> None:
    # regression (fuzz): a transcript line with "timestamp": [] crashed the Codex parser
    for bad in (
        [],
        {},
        ["2026-01-01"],
        True,
        False,
        float("nan"),
        float("inf"),
        "not a date",
        b"x",
    ):
        assert parse_ts(bad) is None
