"""Sprint 1 OSS readiness gates: clean-room hygiene, multi-author git isolation, packaged _web_dist & v2.1 API."""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from tacit import __version__
from tacit.api.app import create_app
from tacit.collectors.base import CollectorContext
from tacit.collectors.git_harbor import GitCollector
from tacit.core.config import (
    DEFAULT_EXCLUDED_AGY_SESSIONS,
    DEFAULT_EXCLUDED_CODEX_THREADS,
    DEFAULT_PROJECT_ROOTS,
    TacitConfig,
    get_repo_root,
)
from tacit.core.db import TacitDB
from tacit.core.schemas import TraceEvent
from tacit.security.guardrails import TZ, iso
from tacit.substrate.filters import filter_events_silently
from datetime import datetime


# Encoded tokens prevent this gate file itself from containing literal personal/company strings.
_FORBIDDEN_B64 = (
    "YWxhbm5pbmduaW5namlheXU=",
    "5Y2O5Li6",
    "ZW50cmFucw==",
    "RWxhaW5l",
    "TGV2aSBXZWk=",
    "6ZGr5ZOl",
    "5Lqa6aOe",
    "VkMtMTIy",
    "Y2hhcnQ3MHc=",
    "RnJvbnRpZXJDUzI=",
    "RnJvbnRpZXJTV0U=",
    "M2QtZXhwbG9yZQ==",
    "QmVuY2htYXJr56CU56m25bel5L2c5Y+w",
    "ZGVlcHN3ZV9oYXJib3I=",
    "bmwycmVwb19oYXJib3JfdHJ5",
    "OWJhZGJiMGI=",
    "NGFmMWNiMGE=",
    "MDFhMjM0NmU=",
    "6Iux6ZuE6IGU55uf",
    "5omT6YeO",
    "57+h57+g",
    "5bm/5Lic6IGU6YCa",
    "YXBwZW4uY29t",
    "YWxhbl93b3JrX3JlY29yZHM=",
)


def _decode_forbidden() -> list[str]:
    return [base64.b64decode(item).decode("utf-8") for item in _FORBIDDEN_B64]


def test_clean_room_repo_hygiene_gate() -> None:
    repo_root = get_repo_root()
    forbidden = _decode_forbidden()
    scan_targets = [
        repo_root / "tacit",
        repo_root / "web" / "src",
        repo_root / "council-packs",
        repo_root / "tests",
        repo_root / "README.md",
        repo_root / "pyproject.toml",
        repo_root / ".env.example",
    ]
    exclude_dirs = {".git", ".venv", "node_modules", "__pycache__", ".pytest_cache"}
    allowed_suffixes = {".py", ".ts", ".tsx", ".css", ".html", ".js", ".json", ".yaml", ".yml", ".md", ".toml", ".example", ".txt"}

    hits: list[str] = []
    for target in scan_targets:
        if not target.exists():
            continue
        files = [target] if target.is_file() else [
            p for p in target.rglob("*")
            if p.is_file() and not any(part in exclude_dirs for part in p.parts)
        ]
        for path in files:
            if path.name.endswith(".env") and path.name != ".env.example":
                continue
            if path.suffix.lower() not in allowed_suffixes and path.name != ".env.example":
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            low = text.lower()
            for token in forbidden:
                if token.lower() in low:
                    rel = path.relative_to(repo_root)
                    hits.append(f"{rel} matched forbidden token ({len(token)} chars)")

    assert hits == [], f"Clean-room privacy gate failed:\n" + "\n".join(hits[:20])


def test_generic_defaults_and_version() -> None:
    assert __version__ == "3.2.0"
    assert DEFAULT_PROJECT_ROOTS == []
    assert DEFAULT_EXCLUDED_AGY_SESSIONS == []
    assert DEFAULT_EXCLUDED_CODEX_THREADS == []
    assert TacitConfig().git_author_filter_enabled is True


def test_git_collector_isolates_own_author_and_noreply(tmp_path: Path) -> None:
    repo = tmp_path / "projects" / "shared-oss"
    repo.mkdir(parents=True)

    def git(*args: str, env_extra: dict[str, str] | None = None) -> None:
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, capture_output=True, text=True)

    git("init")
    git("config", "user.name", "Tacit Builder")
    git("config", "user.email", "builder@oss.dev")

    ts = "2026-12-27T11:00:00+08:00"
    (repo / "a.txt").write_text("own commit\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-m", "Own feature commit", env_extra={"GIT_AUTHOR_DATE": ts, "GIT_COMMITTER_DATE": ts})

    (repo / "b.txt").write_text("teammate commit\n", encoding="utf-8")
    git("add", "b.txt")
    git(
        "commit",
        "-m",
        "Teammate refactor",
        env_extra={
            "GIT_AUTHOR_NAME": "Teammate One",
            "GIT_AUTHOR_EMAIL": "teammate@corp.dev",
            "GIT_AUTHOR_DATE": ts,
            "GIT_COMMITTER_DATE": ts,
        },
    )

    (repo / "c.txt").write_text("noreply commit\n", encoding="utf-8")
    git("add", "c.txt")
    git(
        "commit",
        "-m",
        "Web merge commit",
        env_extra={
            "GIT_AUTHOR_NAME": "OtherHandle",
            "GIT_AUTHOR_EMAIL": "123456+builder@users.noreply.github.com",
            "GIT_AUTHOR_DATE": ts,
            "GIT_COMMITTER_DATE": ts,
        },
    )

    db = TacitDB(db_path=tmp_path / "tacit.db")
    cfg = TacitConfig(project_roots=[str(repo.parent)], obsidian_vaults=[], git_author_filter_enabled=True)
    ctx = CollectorContext(
        config=cfg,
        db=db,
        start=datetime(2026, 12, 26, 0, 0, tzinfo=TZ),
        until=datetime(2026, 12, 28, 0, 0, tzinfo=TZ),
        rescan=True,
        home=tmp_path,
        deadline_monotonic=1e12,
        exclusions=[],
    )
    res = GitCollector().collect(ctx)
    subjects = [ev.title for ev in res.events]
    assert len(res.events) == 2
    assert any("Own feature commit" in s for s in subjects)
    assert any("Web merge commit" in s for s in subjects)
    assert not any("Teammate refactor" in s for s in subjects)


def test_packaged_web_dist_serving_and_cached_crystallize(tmp_path: Path, monkeypatch) -> None:
    packaged_index = get_repo_root() / "tacit" / "_web_dist" / "index.html"
    assert packaged_index.is_file(), "tacit/_web_dist/index.html must be built before running OSS readiness gate"

    monkeypatch.setenv("TACIT_HOME", str(tmp_path / "home"))
    app = create_app(db_path=tmp_path / "home" / "tacit.db", serve_static=True)
    db: TacitDB = app.state.db
    db.upsert_folio_v2(
        "2026-12-27",
        "sha-abc",
        "demo-model",
        "openai_compatible",
        {
            "id": "2026-12-27",
            "shortDate": "12.27",
            "displayDate": "DEC 27",
            "weekday": "SUNDAY",
            "shippedLabel": "1 项封盘",
            "flowLabel": "DEEP FLOW 2h 00m",
            "dayThesis": "Completed clean-room single-package build and verified zero leaks.",
            "headline": "单包发布与洁净基线",
            "dayOverview": "All OSS readiness gates turned green.",
            "dayStats": [{"v": "0", "k": "泄露"}],
            "openLoops": ["Tag v2.1.0 release"],
            "nextFirstCut": "Run wheel verification.",
            "spectrum": [[10.0, 12.0, "ENGINEERING"]],
            "tiles": [],
            "bundleSha256": "sha-abc",
        },
        iso(datetime(2026, 12, 27, 18, 0, tzinfo=TZ)),
    )
    import hashlib, json

    digest = hashlib.sha256(json.dumps([("2026-12-27", "sha-abc")], ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    db.upsert_crystallization_v2(
        f"crystal:8:{digest}",
        "2026-12-27",
        {
            "windowLabel": "2026-12-27",
            "weekly": "Cached weekly summary",
            "star": "Cached STAR bullet",
            "compiledModel": "demo-model",
            "compiledProvider": "openai_compatible",
            "compiledAt": "2026-12-27T18:05:00+08:00",
            "daysCovered": ["2026-12-27"],
        },
        "2026-12-27T18:05:00+08:00",
    )

    client = TestClient(app)
    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert "text/html" in root_resp.headers.get("content-type", "")

    health = client.get("/api/v1/health").json()
    assert health["version"] == __version__

    cached_resp = client.get("/api/v2/crystallize?days=8")
    assert cached_resp.status_code == 200
    body = cached_resp.json()
    assert body["cached"]["weekly"] == "Cached weekly summary"
    assert body["cached"]["star"] == "Cached STAR bullet"


def test_uncoupled_obsidian_vault_events_silently_dropped(tmp_path: Path) -> None:
    cfg = TacitConfig(obsidian_vaults=[], silent_filter_enabled=True)
    vault_ev = TraceEvent(
        event_id="ev-vault-1",
        source="codex",
        kind="user_intent",
        occurred_at="2026-12-27T10:00:00+08:00",
        day="2026-12-27",
        thread_id="t-v",
        project="demo_vault",
        cwd=str(tmp_path / "obsidian_vaults" / "demo_vault"),
        title="vault note",
        role="user",
        excerpt="personal note",
        source_ref=str(tmp_path / "obsidian_vaults" / "demo_vault" / "note.md"),
    )
    clean, stats = filter_events_silently([vault_ev], cfg, repo_root=tmp_path / "tacit-self")
    assert clean == []
    assert stats["self_or_cron"] == 1
