"""The scheduled workflows (tasks 1.12, 2.13, 5.11): GitHub keeps time, the Railway backend runs the work."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from src.weekly_loop.schedule_gate import CATCH_UP_WINDOW, SCHEDULED_CRON

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
NAMES = ["weekly-pulse", "weekly-ingestion", "republish-pulse"]


def trigger_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "trigger_and_wait", ROOT / "scripts" / "ci" / "trigger_and_wait.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8"))


def text(name: str) -> str:
    return (WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8")


def triggers(wf: dict) -> dict:
    return wf.get("on") or wf[True]  # PyYAML reads the key `on` as the boolean True


def steps(wf: dict) -> list[dict]:
    (job,) = wf["jobs"].values()
    return job["steps"]


def utc_minutes(cron: str) -> int:
    minute, hour, *_ = cron.split()
    return int(hour) * 60 + int(minute)


@pytest.fixture(scope="module")
def weekly() -> dict:
    return load("weekly-pulse")


@pytest.fixture(scope="module")
def ingestion() -> dict:
    return load("weekly-ingestion")


class TestSchedule:
    def test_the_scheduled_cron_is_monday_0900_ist(self, weekly):
        crons = [c["cron"] for c in triggers(weekly)["schedule"]]
        assert crons[0] == SCHEDULED_CRON
        assert SCHEDULED_CRON.split()[2:] == ["*", "*", "1"]
        assert utc_minutes(SCHEDULED_CRON) + 330 == 9 * 60

    def test_the_catch_up_hits_come_three_and_six_hours_later(self, weekly):
        crons = [c["cron"] for c in triggers(weekly)["schedule"]]
        gaps = [utc_minutes(c) - utc_minutes(SCHEDULED_CRON) for c in crons]
        assert gaps == [0, 180, 360] and timedelta(minutes=gaps[-1]) == CATCH_UP_WINDOW

    def test_ingestion_runs_one_hour_before_the_pulse(self, ingestion):
        ing = triggers(ingestion)["schedule"][0]["cron"]
        assert ing.split()[2:] == ["*", "*", "1"] and utc_minutes(ing) + 330 == 8 * 60
        assert utc_minutes(SCHEDULED_CRON) - utc_minutes(ing) == 60

    def test_both_can_be_started_by_hand_and_nothing_runs_on_pushes(self, weekly, ingestion):
        for wf in (weekly, ingestion):
            assert "workflow_dispatch" in triggers(wf)
            assert not {"push", "pull_request", "pull_request_target"} & set(triggers(wf))

    def test_a_dispatch_defaults_to_the_safe_preview(self, weekly):
        inp = triggers(weekly)["workflow_dispatch"]["inputs"]["trigger"]
        assert inp["default"] == "manual" and inp["options"] == ["manual", "catch_up"]


@pytest.mark.parametrize("name", NAMES)
class TestEveryWorkflowOnlyCallsTheBackend:
    def test_one_concurrency_group_that_never_cancels(self, name):
        assert load(name)["concurrency"] == {"group": "groww-state", "cancel-in-progress": False}

    def test_the_credentials_are_github_secrets_and_never_printed(self, name):
        (job,) = load(name)["jobs"].values()
        assert job["env"] == {
            "BACKEND_URL": "${{ secrets.BACKEND_URL }}",
            "API_TOKEN": "${{ secrets.API_TOKEN }}",
        }
        assert "echo $API_TOKEN" not in text(name) and 'echo "$API_TOKEN' not in text(name)

    def test_the_app_database_is_not_restored_saved_or_uploaded_any_more(self, name):
        t = text(name)
        for gone in (
            "actions/cache",
            "upload-artifact",
            "groww_loop.db",
            "chroma_db",
            "setup_db.py",
            "requirements.lock",
            "OPENAI_API_KEY",
            "GEMINI_API_KEY",
        ):
            assert gone not in t, gone

    def test_it_can_read_the_repo_but_not_write_it(self, name):
        assert load(name)["permissions"] == {"contents": "read"}

    def test_it_installs_nothing(self, name):
        assert "pip install" not in text(name) and "uv " not in text(name)

    def test_it_calls_the_trigger_script_with_the_summary_file(self, name):
        runs = [s["run"] for s in steps(load(name)) if "trigger_and_wait.py" in s.get("run", "")]
        assert len(runs) == 1 and '--summary-file "$GITHUB_STEP_SUMMARY"' in runs[0]


class TestJobs:
    def test_the_pulse_job_outlasts_the_poll_limit(self, weekly):
        limits = trigger_module().LIMITS
        (job,) = weekly["jobs"].values()
        assert job["timeout-minutes"] * 60 > limits["weekly"]

    def test_the_ingestion_job_outlasts_the_poll_limit(self, ingestion):
        (job,) = ingestion["jobs"].values()
        assert job["timeout-minutes"] * 60 > trigger_module().LIMITS["ingestion"]

    def test_the_event_inputs_reach_the_shell_through_env_not_inline(self, weekly):
        step = next(s for s in steps(weekly) if "trigger_and_wait" in s.get("run", ""))
        assert "${{" not in step["run"]
        assert step["env"]["CRON"] == "${{ github.event.schedule }}"
        assert step["env"]["DISPATCH_TRIGGER"] == "${{ inputs.trigger }}"

    def test_the_trigger_the_ingestion_job_sends_is_one_the_endpoint_accepts(self, ingestion):
        step = next(s for s in steps(ingestion) if "trigger_and_wait" in s.get("run", ""))
        assert "'scheduled'" in step["env"]["TRIGGER"] and "'manual'" in step["env"]["TRIGGER"]


class TestRepublishWorkflow:
    @pytest.fixture(scope="class")
    def wf(self):
        return load("republish-pulse")

    def test_it_only_runs_when_dispatched(self, wf):
        assert set(triggers(wf)) == {"workflow_dispatch"}

    def test_the_inputs(self, wf):
        inputs = triggers(wf)["workflow_dispatch"]["inputs"]
        assert inputs["pulse_id"]["required"] is True
        assert inputs["docs_confirmed_absent"]["default"] is False

    def test_inputs_reach_the_shell_through_env_not_inline(self, wf):
        run = next(s for s in steps(wf) if s.get("name") == "Republish")
        assert "${{" not in run["run"] and run["env"]["PULSE_ID"] == "${{ inputs.pulse_id }}"

    def test_the_pulse_id_is_checked_before_anything_else(self, wf):
        first = steps(wf)[0]
        assert "UUID" in first["run"] and "grep -Eq" in first["run"]
