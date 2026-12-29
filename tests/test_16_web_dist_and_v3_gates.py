"""v3.2.0 packaged web dist budgets, SPA routing, clean-room fixtures, and version parity gates."""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Callable

from fastapi.testclient import TestClient

from tacit import __version__
from tacit.api.app import create_app
from tacit.core.config import get_repo_root

_LEGACY_CSS_FILES = frozenset({
    "folio.css",
    "v22-panels.css",
    "v22-workbench.css",
    "v23-glass.css",
})
_MAX_ENTRY_JS_BYTES = 307_200  # 300 KB uncompressed
_MAX_CSS_TOTAL_LINES = 3_500
_TARGET_VERSION = "3.2.0"
_SPA_DEEP_LINKS = (
    "/today",
    "/memory",
    "/memory/K0123456789",
    "/archive",
    "/archive/week/2026-W52",
    "/archive/day/2026-12-28",
    "/settings/agents",
    "/welcome",
)


def _load_decode_forbidden() -> Callable[[], list[str]]:
    module_name = "test_08_sprint1_oss_readiness"
    mod = sys.modules.get(module_name)
    if mod is None:
        sibling = Path(__file__).resolve().parent / f"{module_name}.py"
        spec = importlib.util.spec_from_file_location(module_name, sibling)
        assert spec is not None and spec.loader is not None, f"Failed to load {sibling}"
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    return mod._decode_forbidden


def test_web_dist_assets_complete_and_within_budgets() -> None:
    repo_root = get_repo_root()
    dist_dir = repo_root / "tacit" / "_web_dist"
    index_path = dist_dir / "index.html"
    assets_dir = dist_dir / "assets"

    assert index_path.is_file(), "tacit/_web_dist/index.html must exist"
    assert assets_dir.is_dir(), "tacit/_web_dist/assets/ must exist"

    html = index_path.read_text(encoding="utf-8")
    html_low = html.lower()
    assert "v2.1" not in html_low, "index.html must not contain hardcoded legacy version v2.1"
    assert "v2.2" not in html_low, "index.html must not contain hardcoded legacy version V2.2"

    script_refs = re.findall(r'<script\b[^>]*\bsrc=["\'](/assets/[^"\']+)["\']', html, flags=re.IGNORECASE)
    link_refs = re.findall(r'<link\b[^>]*\bhref=["\'](/assets/[^"\']+)["\']', html, flags=re.IGNORECASE)
    assert script_refs, "index.html must reference at least one /assets/ script"
    assert link_refs, "index.html must reference at least one /assets/ link"

    assets_root = assets_dir.resolve()
    for ref in [*script_refs, *link_refs]:
        clean_ref = ref.split("?", 1)[0].split("#", 1)[0]
        rel = clean_ref.removeprefix("/assets/")
        asset_path = (assets_dir / rel).resolve()
        assert asset_path.is_relative_to(assets_root), f"Asset reference escapes assets dir: {ref}"
        assert asset_path.is_file(), f"Asset referenced by index.html is missing: {ref}"

    entry_chunks = sorted(assets_dir.glob("index-*.js"))
    assert entry_chunks, "Expected main entry JS chunk matching index-*.js"
    for chunk in entry_chunks:
        size = chunk.stat().st_size
        assert size <= _MAX_ENTRY_JS_BYTES, (
            f"Main entry JS chunk {chunk.name} exceeds budget: {size} bytes > {_MAX_ENTRY_JS_BYTES} bytes"
        )

    web_dir = repo_root / "web"
    css_files = sorted((web_dir / "src").rglob("*.css"))
    assert css_files, "Expected CSS files under web/src/"
    total_css_lines = sum(len(path.read_text(encoding="utf-8").splitlines()) for path in css_files)
    assert total_css_lines <= _MAX_CSS_TOTAL_LINES, (
        f"Combined web/src/**/*.css line count exceeds budget: {total_css_lines} > {_MAX_CSS_TOTAL_LINES}"
    )

    found_legacy_css: list[str] = []
    for root in (web_dir, dist_dir):
        for path in root.rglob("*"):
            if not path.is_file() or "node_modules" in path.parts:
                continue
            if path.name.lower() in _LEGACY_CSS_FILES:
                found_legacy_css.append(str(path.relative_to(repo_root)))
    assert found_legacy_css == [], f"Legacy CSS files must be removed: {found_legacy_css}"

    assert not (web_dir / "tailwind.config.js").exists(), "web/tailwind.config.js must not exist"
    assert not (web_dir / "postcss.config.js").exists(), "web/postcss.config.js must not exist"

    # Guard against lazy-loaded feature stylesheets being silently tree-shaken when bypassing barrel index.ts.
    dist_css_blob = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(assets_dir.glob("*.css"))
    )
    for selector in (".ar-strip-list", ".ar-week-grid", ".ar-rep-body", ".ar-detail-grid"):
        assert selector in dist_css_blob, (
            f"Compiled dist CSS is missing archive rule {selector}; ensure lazy entry imports archive.css"
        )


def test_spa_deep_links_return_index_html(isolated_home: Path, tmp_path: Path) -> None:
    _ = isolated_home
    index_path = get_repo_root() / "tacit" / "_web_dist" / "index.html"
    assert index_path.is_file(), "tacit/_web_dist/index.html must exist"
    index_bytes = index_path.read_bytes()

    app = create_app(db_path=tmp_path / "tacit.db", serve_static=True)
    client = TestClient(app)

    for route in _SPA_DEEP_LINKS:
        resp = client.get(route)
        assert resp.status_code == 200, f"Expected 200 for SPA route {route}, got {resp.status_code}"
        content_type = resp.headers.get("content-type", "").lower()
        assert "text/html" in content_type, f"Expected text/html for {route}, got {content_type!r}"
        assert resp.content == index_bytes, f"Expected index.html body for SPA route {route}"

    missing_api = client.get("/api/v2/does-not-exist")
    assert missing_api.status_code == 404
    assert "text/html" not in missing_api.headers.get("content-type", "").lower()
    assert 'id="root"' not in missing_api.text


def test_clean_room_demo_and_replay_fixtures() -> None:
    repo_root = get_repo_root()
    forbidden = _load_decode_forbidden()()
    assert forbidden, "Forbidden token list must not be empty"

    demo_dir = repo_root / "web" / "src" / "demo"
    replay_dir = repo_root / "tests" / "replay"
    dist_dir = repo_root / "tacit" / "_web_dist"

    demo_files = sorted(p for p in demo_dir.rglob("*") if p.is_file())
    replay_files = sorted(p for p in replay_dir.rglob("*") if p.is_file())
    dist_js_files = sorted(p for p in dist_dir.rglob("*.js") if p.is_file())

    assert demo_files, "Expected files under web/src/demo/"
    assert replay_files, "Expected files under tests/replay/"
    assert dist_js_files, "Expected JS bundle files under tacit/_web_dist/"

    hits: list[str] = []
    for path in [*demo_files, *replay_files, *dist_js_files]:
        low = path.read_text(encoding="utf-8", errors="ignore").lower()
        for token in forbidden:
            if token.lower() in low:
                rel = path.relative_to(repo_root)
                hits.append(f"{rel} matched forbidden token ({len(token)} chars)")

    assert hits == [], "Clean-room privacy gate failed:\n" + "\n".join(hits[:20])


def test_version_parity_across_manifests(isolated_home: Path, tmp_path: Path) -> None:
    _ = isolated_home
    repo_root = get_repo_root()

    pyproject_data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    pyproject_version = pyproject_data["project"]["version"]

    package_json = json.loads((repo_root / "web" / "package.json").read_text(encoding="utf-8"))
    web_version = package_json["version"]

    app = create_app(db_path=tmp_path / "tacit.db", serve_static=True)
    client = TestClient(app)

    health_resp = client.get("/api/v1/health")
    assert health_resp.status_code == 200
    health_version = health_resp.json()["version"]

    state_resp = client.get("/api/v2/state")
    assert state_resp.status_code == 200
    state_version = state_resp.json()["version"]

    versions = {
        "tacit.__version__": __version__,
        "pyproject.toml": pyproject_version,
        "web/package.json": web_version,
        "/api/v1/health": health_version,
        "/api/v2/state": state_version,
    }
    assert versions == {key: _TARGET_VERSION for key in versions}, f"Version mismatch: {versions}"
