#!/usr/bin/env python
"""
trigger_and_wait.py — what the scheduled GitHub workflows do (plan task 5.11, arch §11.5).

GitHub only keeps time. This script calls the authenticated trigger endpoint on the Railway backend, then polls the
run until it finishes, so the job's colour is the run's outcome. Standard library only: the job installs nothing.

    BACKEND_URL=https://... API_TOKEN=... python scripts/ci/trigger_and_wait.py weekly --event schedule --cron "30 3 * * 1"
    python scripts/ci/trigger_and_wait.py ingestion --trigger scheduled
    python scripts/ci/trigger_and_wait.py republish --pulse-id <uuid> [--docs-confirmed-absent]

Exit codes: 0 done (or nothing to do), 1 failed / missed / abandoned, 3 the weekly run did not publish cleanly
(blocked, partially published), 4 still running at the time limit, 5 the backend could not be reached.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

Http = Callable[[str, str, dict[str, Any] | None], tuple[int, dict[str, Any]]]

OK, FAILED, NOT_CLEAN, TIMEOUT, UNREACHABLE = 0, 1, 3, 4, 5
LIMITS = {"ingestion": 30 * 60, "weekly": 45 * 60, "republish": 15 * 60}
PIPELINE = {"ingestion": "ingestion", "weekly": "weekly_loop"}


def classify(kind: str, status: str) -> int | None:
    """The exit code for a finished run status, or None while it is still running."""
    if status == "running":
        return None
    if kind == "ingestion":
        return OK if status in ("succeeded", "succeeded_with_failures") else FAILED
    if kind == "weekly":
        return (
            OK
            if status in ("succeeded", "preview")
            else NOT_CLEAN
            if status in ("blocked", "partially_published", "failed")
            else FAILED
        )
    return FAILED


def make_http(base: str, token: str) -> Http:
    def call(method: str, path: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
        req.add_header("Authorization", f"Bearer {token}")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 - the URL is our own secret
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {}

    return call


def refusal_reason(code: int, out: dict[str, Any]) -> str:
    """Why the backend refused: its error code (FastAPI nests it under ``detail``), or what the status means."""
    detail = out.get("detail")
    reason = out.get("error") or (detail.get("error") if isinstance(detail, dict) else detail)
    hint = {
        401: "the API_TOKEN secret does not match the backend's API_TOKEN",
        503: "the backend has no API_TOKEN set (api_not_configured) or is not ready",
    }.get(code, "")
    return " - ".join(str(x) for x in (reason, hint) if x)


def say(level: str, text: str) -> None:
    print(f"::{level}::{text}" if level in ("error", "warning") else text, flush=True)


def wait_for_backend(http: Http, sleep: Callable[[float], None], tries: int = 30) -> bool:
    """/healthz is 503 while the model loads and the host may be mid-deploy: give it up to about five minutes."""
    for _ in range(tries):
        try:
            if http("GET", "/healthz", None)[0] == 200:
                return True
        except OSError:
            pass
        sleep(10)
    return False


def poll(
    http: Http,
    kind: str,
    run: dict[str, Any],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    every: float = 20,
) -> tuple[int, dict[str, Any]]:
    deadline = clock() + LIMITS[kind]
    misses = 0
    last: dict[str, Any] = run
    while clock() < deadline:
        try:
            path = (
                f"/api/runs/{run['run_id']}"
                if run.get("run_id")
                else f"/api/runs?pipeline={PIPELINE[kind]}&limit=1"
            )
            code, body = http("GET", path, None)
            misses = 0
        except OSError:
            # The backend restarting (a deploy) is survivable for a few minutes; the run it killed shows as abandoned.
            misses += 1
            if misses > 15:
                return UNREACHABLE, last
            sleep(every)
            continue
        if code == 200:
            row = body if "status" in body else (body.get("items") or [{}])[0]
            if row.get("status"):
                last = row
                done = classify(kind, row["status"])
                if done is not None:
                    return done, row
        sleep(every)
    return TIMEOUT, last


def run(
    args: argparse.Namespace,
    http: Http,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    summary = Path(args.summary_file) if args.summary_file else None

    def note(text: str) -> None:
        say("notice", text)
        if summary:
            with summary.open("a", encoding="utf-8") as fh:
                fh.write(text + "\n\n")

    if not wait_for_backend(http, sleep):
        say("error", "backend_unreachable: /healthz did not answer 200 in time")
        return UNREACHABLE

    if args.kind == "republish":
        body = {"docs_confirmed_absent": args.docs_confirmed_absent}
        code, out = http("POST", f"/api/pulses/{args.pulse_id}/republish", body)
        note(f"Republish: HTTP {code} {json.dumps(out, sort_keys=True)}")
        return (
            OK
            if code == 200 and out.get("status") in ("published", "succeeded")
            else NOT_CLEAN
            if code == 200
            else FAILED
        )

    if args.kind == "ingestion":
        code, out = http("POST", "/api/schedule/ingestion", {"trigger": args.trigger})
    else:
        code, out = http(
            "POST",
            "/api/schedule/weekly",
            {
                "event": args.event,
                "cron": args.cron or None,
                "dispatch_trigger": args.dispatch_trigger or None,
            },
        )
    if code not in (200, 202):
        say("error", f"trigger_refused: HTTP {code} {refusal_reason(code, out)}")
        return FAILED
    action = out.get("action")
    if action == "skip":
        note(f"Nothing to do this time ({out.get('reason')}).")
        return OK
    if action == "missed":
        say(
            "error",
            "The weekly run due at 09:00 IST did not happen and is more than 6 hours late. It is recorded as missed; dispatch this workflow to publish the week.",
        )
        return FAILED
    note(f"Started {args.kind} run {out.get('run_id')} ({out.get('trigger')}).")
    exit_code, row = poll(http, args.kind, out, sleep, clock)
    status = row.get("status")
    text = f"{args.kind} run {row.get('run_id')}: {status}\n\n```json\n{json.dumps(row.get('summary'), indent=2, default=str)}\n```"
    note(text)
    if exit_code == OK and status == "succeeded_with_failures":
        say("warning", "ingestion finished with some sources failing; see the run summary")
    if exit_code == FAILED and status == "abandoned":
        say(
            "error",
            "The run was abandoned (the backend restarted during it). The next catch-up hit reruns it.",
        )
    elif exit_code not in (OK,):
        say("error", f"{args.kind} run ended {status or 'unknown'} (exit {exit_code})")
    return exit_code


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    sub = ap.add_subparsers(dest="kind", required=True)
    ing = sub.add_parser("ingestion")
    ing.add_argument("--trigger", choices=["scheduled", "manual"], default="scheduled")
    wk = sub.add_parser("weekly")
    wk.add_argument("--event", choices=["schedule", "workflow_dispatch"], required=True)
    wk.add_argument("--cron")
    wk.add_argument("--dispatch-trigger", choices=["manual", "catch_up", ""], default="")
    rp = sub.add_parser("republish")
    rp.add_argument("--pulse-id", required=True)
    rp.add_argument("--docs-confirmed-absent", action="store_true")
    for p in (ing, wk, rp):
        p.add_argument("--summary-file", help="the $GITHUB_STEP_SUMMARY file")
    args = ap.parse_args(argv)
    base, token = os.environ.get("BACKEND_URL", ""), os.environ.get("API_TOKEN", "")
    if not base or not token:
        say("error", "BACKEND_URL and API_TOKEN must be set (GitHub secrets)")
        return FAILED
    return run(args, make_http(base, token))


if __name__ == "__main__":
    sys.exit(main())
