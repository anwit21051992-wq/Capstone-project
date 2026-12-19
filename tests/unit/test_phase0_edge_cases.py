"""
Phase 0 edge cases (Docs/edge-case.md §1, rows 0.1–0.10).

Rows already covered elsewhere are pointed to, not repeated:
  0.6  an expired Google token comes back as a non-retryable AUTHENTICATION_REQUIRED, and the
       publishers raise an alert for it: tests/unit/test_workspace_mcp.py, test_publishers.py.
"""

from __future__ import annotations

import ast
import copy
import re
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine
from tenacity import wait_none

from src.core import llm
from src.core.clock import FrozenClock
from src.core.config import settings
from src.core.db import Alert, PipelineRun
from src.core.embedder import FakeEmbedder
from src.core.pii import PIIRedactor
from src.core.preflight import StoreUnavailable, check_stores
from src.core.registry import SourceRegistry
from src.core.vector_store import VectorStore
from src.ingestion.pipeline import EMPTY_REGISTRY_CODE, EmptyRegistryError, run_ingestion

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_YAML = ROOT / "config" / "source_registry.yaml"
_T0 = datetime(2026, 12, 15, 3, 0, tzinfo=UTC)


# ── 0.1 / 0.2  registry validation ────────────────────────────────────────────


def _registry_from(tmp_path: Path, raw: dict) -> SourceRegistry:
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return SourceRegistry(path=path)


@pytest.fixture
def raw_registry() -> dict:
    return yaml.safe_load(REGISTRY_YAML.read_text(encoding="utf-8"))


class TestRegistryValidation:
    """0.1: a bad registry fails when it is loaded, with the bad field named."""

    def test_duplicate_scheme_id_is_rejected_and_named(self, tmp_path, raw_registry) -> None:
        raw = copy.deepcopy(raw_registry)
        raw["sources"].append(copy.deepcopy(raw["sources"][0]))
        dupe = raw["sources"][0]["scheme_id"]
        with pytest.raises(ValueError, match=f"duplicate scheme_id.*{dupe}"):
            _registry_from(tmp_path, raw)

    def test_missing_field_is_rejected_and_named(self, tmp_path, raw_registry) -> None:
        raw = copy.deepcopy(raw_registry)
        del raw["sources"][2]["source_url"]
        with pytest.raises(ValueError, match=r"sources\.2\.source_url"):
            _registry_from(tmp_path, raw)

    def test_bad_url_is_rejected(self, tmp_path, raw_registry) -> None:
        raw = copy.deepcopy(raw_registry)
        raw["sources"][0]["source_url"] = "ftp://groww.in/x"
        with pytest.raises(ValueError, match="source_url"):
            _registry_from(tmp_path, raw)

    def test_the_shipped_registry_has_unique_ids(self) -> None:
        ids = [s.scheme_id for s in SourceRegistry(path=REGISTRY_YAML).all_schemes()]
        assert len(ids) == len(set(ids))


class TestEmptyRegistry:
    """0.2: an empty registry loads, but ingestion must not report a quiet success."""

    def test_empty_registry_loads(self, tmp_path, raw_registry) -> None:
        raw = {**raw_registry, "sources": []}
        assert _registry_from(tmp_path, raw).active_sources() == []

    async def test_ingestion_fails_loudly(self, tmp_path, raw_registry, db_session) -> None:
        registry = _registry_from(tmp_path, {**raw_registry, "sources": []})
        clock = FrozenClock(_T0)

        class NoFetch:
            async def fetch(self, source):  # pragma: no cover - must never be called
                raise AssertionError("nothing to fetch")

        with pytest.raises(EmptyRegistryError):
            await run_ingestion(
                db_session,
                registry=registry,
                fetcher=NoFetch(),
                embedder=FakeEmbedder(),
                store=VectorStore.in_memory("t_phase0_empty"),
                clock=clock,
            )

        run = (await db_session.execute(select(PipelineRun))).scalars().one()
        assert run.status == "failed"
        alerts = (await db_session.execute(select(Alert))).scalars().all()
        assert [(a.code, a.severity) for a in alerts] == [(EMPTY_REGISTRY_CODE, "error")]


# ── 0.3  stores unreachable at boot ───────────────────────────────────────────


class _DownVectorStore:
    def heartbeat(self) -> bool:
        return False


class TestStoresAtBoot:
    async def test_unreachable_metadata_store_is_named(self, tmp_path) -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'no' / 'such' / 'x.db'}")
        try:
            with pytest.raises(StoreUnavailable, match="DATABASE_URL") as err:
                await check_stores(engine, VectorStore.in_memory("t_phase0_a"), 2)
            assert err.value.store == "metadata"
        finally:
            await engine.dispose()

    async def test_unreachable_vector_store_is_named(self, tmp_path) -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ok.db'}")
        try:
            with pytest.raises(StoreUnavailable, match="CHROMA_PERSIST_DIR") as err:
                await check_stores(engine, _DownVectorStore(), 2)  # type: ignore[arg-type]
            assert err.value.store == "vector"
        finally:
            await engine.dispose()

    async def test_healthy_stores_pass(self, tmp_path) -> None:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'ok.db'}")
        try:
            await check_stores(engine, VectorStore.in_memory("t_phase0_b"), 2)
        finally:
            await engine.dispose()

    async def test_app_refuses_to_start_when_preflight_fails(self) -> None:
        from src.interface.api import create_app

        async def down() -> None:
            raise StoreUnavailable("metadata", "metadata store unreachable")

        app = create_app(preflight=down)
        with pytest.raises(StoreUnavailable):
            async with app.router.lifespan_context(app):
                pass  # pragma: no cover - the lifespan must raise before this


# ── 0.4 / 0.5  LLM provider key and rate limit ────────────────────────────────


class TestLLMKey:
    @pytest.mark.parametrize(
        ("provider", "env_var", "field"),
        [
            ("gemini", "GEMINI_API_KEY", "gemini_api_key"),
            ("openai", "OPENAI_API_KEY", "openai_api_key"),
        ],
    )
    def test_missing_key_names_the_setting(self, monkeypatch, provider, env_var, field) -> None:
        monkeypatch.setattr(settings, "llm_provider", provider)
        monkeypatch.setattr(settings, field, "")
        with pytest.raises(RuntimeError, match=env_var):
            llm._build_provider()

    @pytest.mark.parametrize(
        "exc",
        [
            type("Denied", (Exception,), {"status_code": 401})("Incorrect API key"),
            type("Forbidden", (Exception,), {"status_code": 403})("key revoked"),
            type("BadKey", (Exception,), {"code": 400})(
                "API key not valid. Please pass a valid API key."
            ),
        ],
    )
    async def test_revoked_key_gives_an_actionable_error(self, exc) -> None:
        client = llm.LLMClient.__new__(llm.LLMClient)

        class Rejecting:
            name = "gemini"

            async def generate(self, **_):
                raise exc

        client._provider = Rejecting()
        with pytest.raises(llm.LLMAuthError, match="GEMINI_API_KEY"):
            await client.generate("hi")

    def test_a_plain_bad_request_is_not_mistaken_for_a_bad_key(self) -> None:
        bad = type("Bad", (Exception,), {"code": 400})("prompt too long")
        assert not llm._is_auth_failure(bad)

    async def test_auth_failures_are_not_retried(self) -> None:
        calls = 0

        @llm._make_retry()
        async def call() -> None:
            nonlocal calls
            calls += 1
            raise type("Denied", (Exception,), {"status_code": 401})("no")

        call.retry.wait = wait_none()  # type: ignore[attr-defined]
        with pytest.raises(Exception, match="no"):
            await call()
        assert calls == 1


class TestLLMRateLimitAtStartup:
    async def test_429_on_the_first_call_is_retried_not_fatal(self) -> None:
        from google.genai import errors as genai_errors

        calls = 0

        @llm._make_retry()
        async def health_check() -> str:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise genai_errors.ClientError(429, {"error": {"message": "rate limited"}})
            return "ok"

        health_check.retry.wait = wait_none()  # type: ignore[attr-defined]
        assert await health_check() == "ok"
        assert calls == 2

    async def test_a_429_that_never_clears_stops_after_a_bounded_number_of_tries(self) -> None:
        from google.genai import errors as genai_errors

        calls = 0

        @llm._make_retry()
        async def health_check() -> None:
            nonlocal calls
            calls += 1
            raise genai_errors.ClientError(429, {"error": {"message": "rate limited"}})

        health_check.retry.wait = wait_none()  # type: ignore[attr-defined]
        with pytest.raises(genai_errors.ClientError):
            await health_check()
        assert calls == 3  # no crash loop: the caller gets the error and decides


# ── 0.7 / 0.8  PII regex coverage ─────────────────────────────────────────────

REDACTOR = PIIRedactor()

#: Obfuscated and non-Indian shapes that must be caught (0.7). Each is (text, expected flag).
OBFUSCATED_POSITIVES = [
    ("PAN is AB CDE1234F please", "pan"),
    ("PAN is ABCDE-1234-F please", "pan"),
    ("PAN is ABC DE 1234 F please", "pan"),
    ("PAN is abcde1234f please", "pan"),
    ("Aadhaar 2345 5678 9012", "aadhaar"),  # no-break spaces
    ("Aadhaar 2345 5678 9012", "aadhaar"),  # em spaces
    ("Aadhaar 2345-5678-9012", "aadhaar"),
    ("call +1 415 555 2671", "phone"),
    ("call +1 (415) 555-2671", "phone"),
    ("call +44 7911 123456", "phone"),
    ("call +971 50 123 4567", "phone"),
    ("call 98765 43210", "phone"),
    ("call 98765-43210", "phone"),
    ("call 987 654 3210", "phone"),
    ("call +91 98765 43210", "phone"),
    ("call 91 98765 43210", "phone"),
]

#: Fund and scheme text that looks numeric but is not PII; it must come through untouched (0.8).
LOOKALIKE_NEGATIVES = [
    "HDFC Mid-Cap Opportunities Fund Direct Growth",
    "HDFC Large Cap Fund NAV 1,234.56 as of 2026",
    "ISIN INF179K01BB8 for the direct plan",
    "IFSC HDFC0001234 is a bank branch code",
    "AMFI scheme code 119551",
    "Expense ratio 0.75% and exit load 1% within 1 year",
    "Minimum SIP 500 and minimum lumpsum 5000",
    "Returns of +12.5% over 3 years, +8.25% over 5 years",
    "The fund was launched on 2013-01-01 with a corpus of 1234567 crore",
    "ELSS lock-in 3 years, 2025-26 tax year",
    "Fund size 25,000 crore, 52 weeks high 245.80",
]


class TestPIIObfuscation:
    @pytest.mark.parametrize(("text", "flag"), OBFUSCATED_POSITIVES)
    def test_obfuscated_pii_is_redacted(self, text: str, flag: str) -> None:
        result = REDACTOR.redact(text)
        assert flag in result.flags, result.text
        assert result.text != text
        assert not re.search(r"\d{4}", result.text.replace("[", "")), (
            result.text
        )  # no digit run left

    @pytest.mark.parametrize("text", LOOKALIKE_NEGATIVES)
    def test_scheme_and_fund_text_is_not_over_redacted(self, text: str) -> None:
        result = REDACTOR.redact(text)
        assert result.text == text
        assert result.flags == []


# ── 0.9  logging must go through the PII filter ───────────────────────────────

LOGGING_MODULE = Path("src") / "core" / "logging.py"


def find_log_bypasses(source: str) -> list[str]:
    """What in *source* would write output without passing the PII filter."""
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found += [f"import {a.name}" for a in node.names if a.name == "logging"]
        elif isinstance(node, ast.ImportFrom):
            if node.module == "logging":
                found.append("from logging import ...")
            if node.module == "structlog" and any(
                a.name in {"get_logger", "getLogger"} for a in node.names
            ):
                found.append("from structlog import get_logger")
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id == "print":
                found.append("print()")
            elif (
                isinstance(fn, ast.Attribute)
                and isinstance(fn.value, ast.Name)
                and (fn.value.id, fn.attr)
                in {("structlog", "get_logger"), ("logging", "getLogger")}
            ):
                found.append(f"{fn.value.id}.{fn.attr}()")
    return found


class TestLoggingBypassGuard:
    """The gate itself must catch each bypass, or a clean scan of src/ proves nothing."""

    @pytest.mark.parametrize(
        "snippet",
        [
            "print('raw', text)",
            "import logging\nlogging.getLogger('x').info(text)",
            "from logging import getLogger",
            "import structlog\nlog = structlog.get_logger('x')",
            "from structlog import get_logger",
        ],
    )
    def test_guard_detects_bypasses(self, snippet: str) -> None:
        assert find_log_bypasses(snippet)

    def test_guard_allows_the_wrapper(self) -> None:
        assert not find_log_bypasses(
            "from src.core.logging import get_logger\nlog = get_logger(__name__)\nlog.info('x', n=1)"
        )

    def test_no_module_in_src_bypasses_the_pii_filter(self) -> None:
        offenders = {
            str(path.relative_to(ROOT)): hits
            for path in (ROOT / "src").rglob("*.py")
            if path.relative_to(ROOT) != LOGGING_MODULE
            if (hits := find_log_bypasses(path.read_text(encoding="utf-8")))
        }
        assert not offenders, f"use src.core.logging.get_logger instead: {offenders}"


# ── 0.10  dependency drift ────────────────────────────────────────────────────


def _lock_pins() -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith(("#", " ")):
            continue
        name, _, rest = line.partition("==")
        assert rest, f"requirements.lock has an unpinned line: {line!r}"
        pins[re.sub(r"[-_.]+", "-", name.strip().lower())] = rest.split(";")[0].strip()
    return pins


class TestLockfile:
    def test_every_lock_line_is_an_exact_pin(self) -> None:
        pins = _lock_pins()
        assert pins
        assert all(re.fullmatch(r"[0-9][\w.!+]*", v) for v in pins.values())

    def test_every_declared_dependency_is_locked(self) -> None:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        declared = list(project["dependencies"])
        for extra in project.get("optional-dependencies", {}).values():
            declared += extra
        pins = _lock_pins()
        names = {
            re.sub(r"[-_.]+", "-", re.split(r"[\s<>=!~\[;(]", d, maxsplit=1)[0].lower())
            for d in declared
        }
        assert names - set(pins) == set()

    def test_ci_fails_when_the_lock_is_stale(self) -> None:
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        assert "uv pip compile" in ci and "git diff --exit-code requirements.lock" in ci
