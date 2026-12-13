"""scripts/oracle/setup.sh writes a settings file: every key in it must be a real setting."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from src.core.config import Settings

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "oracle" / "setup.sh"


def _template_keys() -> set[str]:
    body = SCRIPT.read_text(encoding="utf-8").split("<<ENV\n", 1)[1].split("\nENV", 1)[0]
    return set(re.findall(r"^([A-Z][A-Z0-9_]*)=", body, re.M))


def test_every_key_written_to_the_settings_file_is_a_setting() -> None:
    known = {name.upper() for name in Settings.model_fields}
    unknown = _template_keys() - known - {"HOST", "PORT"}  # HOST and PORT are read by start.sh
    assert not unknown, unknown


def test_the_secrets_are_generated_and_the_data_is_off_the_code_folder() -> None:
    keys = _template_keys()
    assert {
        "API_TOKEN",
        "HASH_SECRET",
        "DATABASE_URL",
        "CHROMA_PERSIST_DIR",
        "LLM_USAGE_FILE",
    } <= keys
    text = SCRIPT.read_text(encoding="utf-8")
    assert "API_TOKEN=$(gen)" in text and "HASH_SECRET=$(gen)" in text
    assert "/var/lib/groww" in text and '[ ! -f "$ENV_FILE" ]' in text  # never overwritten


def test_the_script_parses() -> None:
    try:
        result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    except FileNotFoundError:
        return
    assert result.returncode == 0, result.stderr
