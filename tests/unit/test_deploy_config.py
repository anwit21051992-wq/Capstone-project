"""The deployment files agree with each other and with Docs/deployment-plan.md (Railway)."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAILWAY = tomllib.loads((ROOT / "railway.toml").read_text(encoding="utf-8"))


def test_railway_settings_follow_the_plan() -> None:
    assert RAILWAY["deploy"]["startCommand"] == "sh scripts/start.sh"
    assert RAILWAY["deploy"]["healthcheckPath"] == "/healthz"
    assert (
        RAILWAY["deploy"]["numReplicas"] == 1
    )  # SQLite and the in-process lock assume one instance
    assert "prefetch_model.py" in RAILWAY["build"]["buildCommand"]
    assert "docker" not in str(RAILWAY).lower()


def test_the_build_installs_the_pinned_lockfile() -> None:
    # Railway copies only requirements.txt before installing, so it must hold the pins itself.
    lock = (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines()
    assert (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines() == lock, (
        "requirements.txt must equal requirements.lock: run `cp requirements.lock requirements.txt`"
    )


def test_python_version_matches_the_lockfile() -> None:
    pinned = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    assert pinned == "3.12" or pinned.startswith(
        "3.12."
    )  # an exact patch can lack a build attestation
    assert "--python-version 3.12" in (ROOT / "requirements.lock").read_text(encoding="utf-8")


def test_start_script_creates_every_data_directory() -> None:
    script = (ROOT / "scripts" / "start.sh").read_text(encoding="utf-8")
    for needle in ("DATABASE_URL", "CHROMA_PERSIST_DIR", "LLM_USAGE_FILE", "alembic upgrade head"):
        assert needle in script


def test_the_database_folder_is_created_whatever_the_url(tmp_path) -> None:
    from src.core.db import ensure_sqlite_dir

    ensure_sqlite_dir(f"sqlite+aiosqlite:///{(tmp_path / 'a' / 'b' / 'x.db').as_posix()}")
    assert (tmp_path / "a" / "b").is_dir()
    ensure_sqlite_dir("sqlite+aiosqlite:///:memory:")  # nothing to create
    ensure_sqlite_dir("postgresql+asyncpg://u:p@h/db")  # not SQLite: untouched


def test_a_pasted_newline_does_not_break_a_setting(monkeypatch) -> None:
    from src.core.config import Settings

    monkeypatch.setenv("EMBEDDING_LOCAL_FILES_ONLY", "true\n")
    monkeypatch.setenv("GEMINI_API_KEY", "  key-123 \n")
    cfg = Settings(_env_file=None)
    assert cfg.embedding_local_files_only is True
    assert cfg.gemini_api_key == "key-123"
