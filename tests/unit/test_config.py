"""configs/default.toml mirrors the Settings defaults; env and TOML precedence."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from memkeep.config import Settings, load_settings

DEFAULT_TOML = Path(__file__).resolve().parents[2] / "configs" / "default.toml"
# advanced knobs intentionally left out of the user-facing default file
ADVANCED = {("ingest", "antiecho_pattern"), ("search", "bm25_weights")}


def test_default_toml_matches_settings_defaults(tmp_path: Path) -> None:
    toml = tomllib.loads(DEFAULT_TOML.read_text(encoding="utf-8"))
    defaults = load_settings(config_file=tmp_path / "absent.toml").model_dump(mode="json")
    seen: set[tuple[str, str]] = set()
    for section, values in toml.items():
        assert section in defaults, section
        for key, value in values.items():
            assert key in defaults[section], f"{section}.{key}"
            assert defaults[section][key] == value, f"{section}.{key}"
            seen.add((section, key))
    all_keys = {(s, k) for s, v in defaults.items() if isinstance(v, dict) for k in v}
    assert all_keys - seen == ADVANCED


def test_toml_then_env_then_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text("[server]\nport = 9000\n[search]\nrrf_k = 10\n", encoding="utf-8")
    s = load_settings(config_file=cfg)
    assert (s.server.port, s.search.rrf_k) == (9000, 10)
    monkeypatch.setenv("MEMKEEP_SERVER__PORT", "9100")
    s = load_settings(config_file=cfg)
    assert (s.server.port, s.search.rrf_k) == (9100, 10)
    s = load_settings(config_file=cfg, overrides={"server": {"port": 9200}})
    assert s.server.port == 9200


def test_data_dir_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MEMKEEP_DATA_DIR", str(tmp_path / "d"))
    assert Settings().resolved_data_dir == tmp_path / "d"
