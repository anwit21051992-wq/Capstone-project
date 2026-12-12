"""render.yaml matches Docs/deployment-plan.md section 2 and keeps secrets out of the repository."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SERVICE = yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))["services"][0]
ENV = {e["key"]: e for e in SERVICE["envVars"]}


def test_service_settings_follow_the_plan() -> None:
    assert SERVICE["runtime"] == "python" and "dockerfile" not in str(SERVICE).lower()
    assert SERVICE["numInstances"] == 1
    assert SERVICE["healthCheckPath"] == "/healthz"
    assert SERVICE["startCommand"] == "sh scripts/start.sh"
    assert "prefetch_model.py" in SERVICE["buildCommand"]
    assert "requirements.lock" in SERVICE["buildCommand"]
    assert SERVICE["autoDeployTrigger"] == "off"


def test_everything_that_must_persist_is_on_the_disk() -> None:
    assert SERVICE["disk"]["mountPath"] == "/data"
    for key in ("DATABASE_URL", "CHROMA_PERSIST_DIR", "LLM_USAGE_FILE"):
        assert "/data/" in ENV[key]["value"], key
    # the model is downloaded at build time into the project folder, never onto the disk
    assert ENV["EMBEDDING_CACHE_DIR"]["value"].startswith("./")


def test_production_flags() -> None:
    assert ENV["APP_ENV"]["value"] == "production"
    assert ENV["REQUIRE_MODEL_READY"]["value"] == "true"
    assert ENV["EMBEDDING_LOCAL_FILES_ONLY"]["value"] == "true"


def test_secrets_are_asked_for_not_stored() -> None:
    for key in ("API_TOKEN", "HASH_SECRET", "OPENAI_API_KEY", "GEMINI_API_KEY", "MCP_SERVER_URL"):
        assert ENV[key].get("sync") is False and "value" not in ENV[key], key


def test_start_script_creates_every_data_directory() -> None:
    script = (ROOT / "scripts" / "start.sh").read_text(encoding="utf-8")
    for needle in ("DATABASE_URL", "CHROMA_PERSIST_DIR", "LLM_USAGE_FILE", "alembic upgrade head"):
        assert needle in script
