"""Deterministic replay regression runner with digest-keyed cassettes."""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import ValidationError

from tacit.core.config import TacitConfig, get_replay_dir, get_repo_root, load_config
from tacit.council.gateway import extract_json_block
from tacit.folio.compiler import FolioLLMCompiler, _prepare_bundle_items
from tacit.folio.schema import FolioDayV2
from tacit.replay.models import (
    ReplayCaseResult,
    ReplayExpectation,
    ReplaySuiteReport,
)

try:
    import rfc8785
except ImportError:  # pragma: no cover - installed as a core dependency
    rfc8785 = None  # type: ignore[assignment]

try:
    from tacit.folio.compiler import find_slop_terms as _compiler_find_slop_terms
except ImportError:  # pragma: no cover
    _compiler_find_slop_terms = None  # type: ignore[assignment]

try:
    from tacit.folio.compiler import (
        _validate_editorial_constraints as _compiler_validate_editorial,
    )
except ImportError:  # pragma: no cover
    _compiler_validate_editorial = None  # type: ignore[assignment]

_FALLBACK_SLOP_TERMS: tuple[str, ...] = (
    "赋能",
    "抓手",
    "生态闭环",
    "闭环赋能",
    "降本增效",
    "范式革命",
    "底层逻辑",
    "总而言之",
    "综上所述",
    "delve",
    "tapestry",
    "game-changer",
    "synergy",
    "paradigm shift",
    "cutting-edge",
)


class _NullDB:
    """No-op DB stub so prompt construction never touches ~/.tacit/tacit.db."""


def _default_fixtures_dir() -> Path:
    return get_repo_root() / "tests" / "replay" / "fixtures"


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _load_expectation(case_dir: Path) -> ReplayExpectation:
    expect_path = case_dir / "expect.yaml"
    if not expect_path.exists():
        return ReplayExpectation(case=case_dir.name)
    raw = yaml.safe_load(expect_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid expect.yaml root in {expect_path}; expected mapping.")
    data = dict(raw)
    data.setdefault("case", case_dir.name)
    return ReplayExpectation.model_validate(data)


def _write_private_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(str(tmp), str(path))
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _canonical_json_bytes(obj: Any) -> bytes:
    if rfc8785 is not None:
        return rfc8785.dumps(obj)
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def compute_prompt_digest(system: str, user: str) -> str:
    """Return the SHA-256 hex digest of the canonical (system, user) prompt pair."""
    return hashlib.sha256(_canonical_json_bytes({"system": system, "user": user})).hexdigest()


def build_case_prompt(
    case_dir: Path,
    system_override: str | None = None,
) -> tuple[str, str, str]:
    """Build deterministic (system, user, prompt_digest) for a replay case directory.

    Uses a clean default TacitConfig (with editorial_style optionally read from the
    case's expect.yaml) so digests remain stable across machines.
    """
    case_path = Path(case_dir)
    bundle_dir = case_path / "bundle"
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing replay bundle manifest: {manifest_path}")

    manifest = _load_json(manifest_path, None)
    if not isinstance(manifest, dict):
        raise ValueError(f"Invalid bundle manifest JSON: {manifest_path}")

    expect = _load_expectation(case_path)
    cfg = TacitConfig(editorial_style=expect.editorial_style)
    compiler = FolioLLMCompiler(db=_NullDB(), config=cfg)  # type: ignore[arg-type]

    proofs, _, _ = _prepare_bundle_items(_load_json(bundle_dir / "proofs.json", []), {})
    decisions, _, _ = _prepare_bundle_items(_load_json(bundle_dir / "decisions.json", []), {})
    open_leads, _, _ = _prepare_bundle_items(_load_json(bundle_dir / "open_leads.json", []), {})
    day = str(manifest.get("day") or case_path.name)

    system = compiler._build_system_folio() if system_override is None else system_override
    user = compiler._build_day_prompt(day, manifest, proofs, decisions, open_leads)
    digest = compute_prompt_digest(system, user)
    return system, user, digest


def discover_cases(
    fixtures_dir: Path | None = None,
    include_private: bool = False,
) -> list[Path]:
    """Discover replay case directories containing bundle/manifest.json."""
    roots: list[Path] = [Path(fixtures_dir) if fixtures_dir is not None else _default_fixtures_dir()]
    if include_private:
        roots.append(get_replay_dir())

    seen: set[Path] = set()
    cases: list[Path] = []
    for root in roots:
        if not root.exists() or not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if not child.is_dir():
                continue
            resolved = child.resolve()
            if resolved in seen:
                continue
            if (child / "bundle" / "manifest.json").exists():
                seen.add(resolved)
                cases.append(child)
    return cases


def _coerce_cassette_value(entry: Any) -> str | None:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        raw_resp = entry.get("raw_response")
        if isinstance(raw_resp, str):
            return raw_resp
        resp = entry.get("response")
        if isinstance(resp, str):
            return resp
        return json.dumps(entry, ensure_ascii=False)
    return None


def load_cassette(case_dir: Path, prompt_digest: str) -> str | None:
    """Load recorded raw LLM output keyed by prompt_digest.

    Checks cassettes/<prompt_digest>.json first, then cassettes/manifest.json.
    """
    cassettes_dir = Path(case_dir) / "cassettes"
    if not cassettes_dir.exists():
        return None

    direct = cassettes_dir / f"{prompt_digest}.json"
    if direct.exists():
        text = direct.read_text(encoding="utf-8")
        try:
            parsed = json.loads(text)
        except ValueError:
            return text
        if isinstance(parsed, dict) and ("raw_response" in parsed or "response" in parsed):
            return _coerce_cassette_value(parsed)
        return text

    manifest_path = cassettes_dir / "manifest.json"
    if manifest_path.exists():
        manifest = _load_json(manifest_path, {})
        if isinstance(manifest, dict):
            nested = manifest.get("cassettes")
            if isinstance(nested, dict) and prompt_digest in nested:
                return _coerce_cassette_value(nested[prompt_digest])
            if prompt_digest in manifest:
                return _coerce_cassette_value(manifest[prompt_digest])
    return None


def save_cassette(case_dir: Path, prompt_digest: str, raw_response: str) -> Path:
    """Persist a recorded LLM response under cassettes/<prompt_digest>.json."""
    target = Path(case_dir) / "cassettes" / f"{prompt_digest}.json"
    payload = {
        "prompt_digest": prompt_digest,
        "raw_response": raw_response,
    }
    _write_private_json(target, payload)
    return target


def _find_slop(text: str) -> list[str]:
    if _compiler_find_slop_terms is not None:
        return list(_compiler_find_slop_terms(text))
    found: list[str] = []
    seen: set[str] = set()
    for term in _FALLBACK_SLOP_TERMS:
        key = term.lower()
        if key in seen:
            continue
        if _term_present(term, text):
            seen.add(key)
            found.append(term)
    return found


def _term_present(term: str, text: str) -> bool:
    if not term or not text:
        return False
    if term.isascii():
        return bool(re.search(rf"\b{re.escape(term)}\b", text, re.IGNORECASE))
    return term.lower() in text.lower()


def _substring_present(needle: str, text: str) -> bool:
    if not needle:
        return True
    return needle.lower() in text.lower()


def _collect_valid_evidence_ids(case_dir: Path) -> tuple[set[str], int]:
    bundle_dir = Path(case_dir) / "bundle"
    valid_ids: set[str] = set()
    tier_a_count = 0
    for name in ("proofs.json", "decisions.json", "open_leads.json"):
        rows = _load_json(bundle_dir / name, [])
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            eid = str(row.get("event_id") or "").strip()
            if eid:
                valid_ids.add(eid)
                if name == "proofs.json":
                    tier_a_count += 1
    return valid_ids, tier_a_count


def _folio_prose_text(folio: FolioDayV2) -> str:
    parts: list[str] = [
        folio.headline,
        folio.dayThesis,
        folio.dayOverview,
        folio.nextFirstCut,
        *folio.openLoops,
    ]
    for tile in folio.tiles:
        parts.extend(
            [
                tile.title,
                tile.summary,
                tile.origin,
                tile.pivot,
                tile.outcome,
                tile.tacitLaw,
                tile.starText,
                *tile.narrative,
            ]
        )
    return "\n".join(p for p in parts if p)


def _folio_searchable_text(folio: FolioDayV2) -> str:
    parts: list[str] = [_folio_prose_text(folio), folio.shippedLabel, folio.flowLabel]
    for stat in folio.dayStats:
        parts.extend([stat.v, stat.k])
    for tile in folio.tiles:
        parts.extend([tile.metric, tile.proofFile, tile.resumeCmd, tile.timeSpan, tile.track])
        parts.extend(line.s for line in tile.proofLines)
    return "\n".join(p for p in parts if p)


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def evaluate_case(
    case_dir: Path,
    raw_response: str,
    expect: ReplayExpectation,
) -> ReplayCaseResult:
    """Run all deterministic replay checks on a raw LLM response without an LLM judge."""
    case_path = Path(case_dir)
    case_name = expect.case or case_path.name
    issues: list[str] = []

    try:
        parsed = extract_json_block(raw_response)
    except Exception as exc:
        return ReplayCaseResult(
            case=case_name,
            case_dir=str(case_path),
            status="fail",
            schema_ok=False,
            checks={"schema": False},
            issues=[f"Invalid JSON payload: {exc}"],
            message=f"JSON parse failed: {exc}",
        )

    if not isinstance(parsed, dict):
        return ReplayCaseResult(
            case=case_name,
            case_dir=str(case_path),
            status="fail",
            schema_ok=False,
            checks={"schema": False},
            issues=["LLM output JSON root must be an object."],
            message="JSON root is not an object.",
        )

    folio_payload = parsed["folio"] if isinstance(parsed.get("folio"), dict) else parsed
    knowledge_payload = parsed.get("knowledge")

    # (1) FolioDayV2 schema check + tile count bounds
    try:
        folio = FolioDayV2.model_validate(folio_payload)
        schema_ok = True
    except ValidationError as exc:
        msg = f"FolioDayV2 schema validation failed: {exc.error_count()} error(s)"
        return ReplayCaseResult(
            case=case_name,
            case_dir=str(case_path),
            status="fail",
            schema_ok=False,
            checks={"schema": False},
            issues=[msg, str(exc)[:400]],
            message=msg,
        )

    tile_count_ok = expect.min_tiles <= len(folio.tiles) <= expect.max_tiles
    if not tile_count_ok:
        issues.append(
            f"tile count {len(folio.tiles)} outside [{expect.min_tiles}, {expect.max_tiles}]"
        )
    schema_check = schema_ok and tile_count_ok

    # (2) Evidence coverage & invalid_evidence check against bundle JSON files
    valid_ids, tier_a_count = _collect_valid_evidence_ids(case_path)
    invalid_ids: list[str] = []
    covered_tiles = 0
    for tile in folio.tiles:
        tile_valid = 0
        for raw_id in tile.evidenceIds:
            eid = str(raw_id).strip()
            if not eid:
                continue
            if eid in valid_ids:
                tile_valid += 1
            else:
                invalid_ids.append(eid)
        if tile_valid > 0:
            covered_tiles += 1

    if folio.tiles:
        coverage = round(covered_tiles / len(folio.tiles), 4)
    else:
        coverage = 0.0 if tier_a_count > 0 else 1.0

    invalid_count = len(invalid_ids)
    evidence_ok = (
        coverage >= expect.min_evidence_coverage and invalid_count <= expect.max_invalid_evidence
    )
    if coverage < expect.min_evidence_coverage:
        issues.append(
            f"evidence coverage {coverage:.2f} < min {expect.min_evidence_coverage:.2f}"
        )
    if invalid_count > expect.max_invalid_evidence:
        issues.append(
            f"invalid_evidence {invalid_count} > max {expect.max_invalid_evidence}: {', '.join(invalid_ids[:5])}"
        )

    # (3) Slop terms & extra banned terms check
    prose = _folio_prose_text(folio)
    slop_terms = _find_slop(prose)
    banned_terms = [t for t in expect.banned_terms_extra if _term_present(t, prose)]
    slop_ok = not slop_terms and not banned_terms
    if slop_terms:
        issues.append(f"AI slop terms found: {', '.join(slop_terms)}")
    if banned_terms:
        issues.append(f"extra banned terms found: {', '.join(banned_terms)}")

    # (4) Editorial constraints (headline length, tile title length, backticks)
    editorial_issues: list[str] = []
    if _compiler_validate_editorial is not None:
        for item in _compiler_validate_editorial(folio, editorial_style=expect.editorial_style):
            # Slop terms are already reported in slop_terms above.
            if "contains AI slop terms:" in item:
                continue
            editorial_issues.append(item)
    if "`" in folio.headline:
        editorial_issues.append("headline must not contain backticks")
    if len(folio.headline) > expect.max_headline_length:
        editorial_issues.append(
            f"headline length {len(folio.headline)} exceeds {expect.max_headline_length} chars"
        )
    for idx, tile in enumerate(folio.tiles, 1):
        if "`" in tile.title:
            editorial_issues.append(f"tile[{idx}].title must not contain backticks")
        if len(tile.title) > expect.max_tile_title_length:
            editorial_issues.append(
                f"tile[{idx}].title length {len(tile.title)} exceeds {expect.max_tile_title_length} chars: {tile.title}"
            )
    editorial_issues = _dedupe(editorial_issues)
    editorial_ok = not editorial_issues
    issues.extend(editorial_issues)

    # (5) must_mention hit rate
    searchable = _folio_searchable_text(folio)
    missing_mentions = [m for m in expect.must_mention if not _substring_present(m, searchable)]
    if expect.must_mention:
        hit_rate = round(
            (len(expect.must_mention) - len(missing_mentions)) / len(expect.must_mention),
            4,
        )
    else:
        hit_rate = 1.0
    mention_ok = hit_rate >= expect.min_must_mention_hit_rate
    if not mention_ok:
        issues.append(
            f"must_mention hit rate {hit_rate:.2f} < min {expect.min_must_mention_hit_rate:.2f}; missing: {', '.join(missing_mentions)}"
        )

    # (6) Optional knowledge extraction assertions when knowledge payload is present
    knowledge_missing: list[str] = []
    knowledge_forbidden_found: list[str] = []
    knowledge_ok = True
    if knowledge_payload is not None and (
        expect.knowledge.must_extract or expect.knowledge.must_not_extract
    ):
        knowledge_text = (
            knowledge_payload
            if isinstance(knowledge_payload, str)
            else json.dumps(knowledge_payload, ensure_ascii=False)
        )
        knowledge_missing = [
            term for term in expect.knowledge.must_extract if not _substring_present(term, knowledge_text)
        ]
        knowledge_forbidden_found = [
            term for term in expect.knowledge.must_not_extract if _substring_present(term, knowledge_text)
        ]
        knowledge_ok = not knowledge_missing and not knowledge_forbidden_found
        if knowledge_missing:
            issues.append(f"knowledge missing: {', '.join(knowledge_missing)}")
        if knowledge_forbidden_found:
            issues.append(f"knowledge forbidden found: {', '.join(knowledge_forbidden_found)}")

    checks = {
        "schema": schema_check,
        "evidence": evidence_ok,
        "anti_slop": slop_ok,
        "editorial": editorial_ok,
        "must_mention": mention_ok,
        "knowledge": knowledge_ok,
    }
    passed = all(checks.values())
    status: Literal["pass", "fail"] = "pass" if passed else "fail"
    message = "ok" if passed else "; ".join(issues)

    return ReplayCaseResult(
        case=case_name,
        case_dir=str(case_path),
        status=status,
        schema_ok=schema_ok,
        coverage=coverage,
        invalid_evidence=invalid_count,
        slop_terms=slop_terms,
        banned_terms=banned_terms,
        editorial_issues=editorial_issues,
        must_mention_hit_rate=hit_rate,
        missing_mentions=missing_mentions,
        knowledge_missing=knowledge_missing,
        knowledge_forbidden_found=knowledge_forbidden_found,
        checks=checks,
        issues=issues,
        message=message,
    )


def _run_coro_sync(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _invoke_live_llm(system: str, user: str) -> str:
    try:
        from tacit.llm.call import complete_json  # type: ignore[import-not-found]
    except ImportError:
        complete_json = None

    if callable(complete_json):
        res = complete_json(system, user, FolioDayV2)
        if asyncio.iscoroutine(res):
            res = _run_coro_sync(res)
        if isinstance(res, tuple) and len(res) >= 1:
            payload = res[0]
            if hasattr(payload, "model_dump"):
                return json.dumps(payload.model_dump(), ensure_ascii=False)
            return payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        if hasattr(res, "model_dump"):
            return json.dumps(res.model_dump(), ensure_ascii=False)
        return res if isinstance(res, str) else json.dumps(res, ensure_ascii=False)

    compiler = FolioLLMCompiler(db=_NullDB(), config=load_config())  # type: ignore[arg-type]
    api_key, provider, base_url, model = compiler._require_key()
    return str(_run_coro_sync(compiler._invoke(api_key, provider, base_url, model, system, user)))


def _load_baseline_cases(baseline_path: Path) -> dict[str, dict[str, Any]]:
    data = _load_json(baseline_path, None)
    if not isinstance(data, dict):
        return {}
    nested = data.get("cases")
    source = nested if isinstance(nested, dict) else data
    out: dict[str, dict[str, Any]] = {}
    for k, v in source.items():
        if isinstance(k, str) and isinstance(v, dict):
            out[k] = v
    return out


def run_replay_suite(
    *,
    fixtures_dir: Path | None = None,
    case_filter: str = "",
    mode: str = "recorded",
    record: bool = False,
    system_override: str | None = None,
    baseline_path: Path | None = None,
    regression_threshold: float = 0.05,
    include_private: bool = False,
) -> ReplaySuiteReport:
    """Execute the deterministic replay suite in recorded or live mode."""
    if mode not in ("recorded", "live"):
        raise ValueError(f"Unsupported replay mode {mode!r}; expected 'recorded' or 'live'.")

    root_dir = Path(fixtures_dir) if fixtures_dir is not None else _default_fixtures_dir()
    cases = discover_cases(fixtures_dir=root_dir, include_private=include_private)
    if case_filter:
        needle = case_filter.strip().lower()
        cases = [c for c in cases if needle in c.name.lower()]

    results: list[ReplayCaseResult] = []
    for case_dir in cases:
        try:
            expect = _load_expectation(case_dir)
            system, user, prompt_digest = build_case_prompt(
                case_dir,
                system_override=system_override,
            )
        except Exception as exc:
            results.append(
                ReplayCaseResult(
                    case=case_dir.name,
                    case_dir=str(case_dir),
                    status="error",
                    issues=[str(exc)],
                    message=str(exc),
                )
            )
            continue

        recorded_to = ""
        if mode == "recorded":
            raw = load_cassette(case_dir, prompt_digest)
            if raw is None:
                miss_msg = f"需重新录制 (cassette miss for prompt_digest={prompt_digest[:12]})"
                results.append(
                    ReplayCaseResult(
                        case=expect.case or case_dir.name,
                        case_dir=str(case_dir),
                        status="miss",
                        prompt_digest=prompt_digest,
                        checks={"cassette": False},
                        issues=[miss_msg],
                        message=miss_msg,
                    )
                )
                continue
        else:
            try:
                raw = _invoke_live_llm(system, user)
            except Exception as exc:
                results.append(
                    ReplayCaseResult(
                        case=expect.case or case_dir.name,
                        case_dir=str(case_dir),
                        status="error",
                        prompt_digest=prompt_digest,
                        checks={"live_invoke": False},
                        issues=[str(exc)],
                        message=str(exc),
                    )
                )
                continue
            if record:
                recorded_to = str(save_cassette(case_dir, prompt_digest, raw))

        res = evaluate_case(case_dir, raw, expect)
        res.prompt_digest = prompt_digest
        if recorded_to:
            res.recorded_to = recorded_to
        results.append(res)

    resolved_baseline = (
        Path(baseline_path) if baseline_path is not None else root_dir / "replay-baseline.json"
    )
    baseline_str = str(resolved_baseline) if resolved_baseline.exists() else ""
    regressions: list[str] = []
    if resolved_baseline.exists():
        baseline_cases = _load_baseline_cases(resolved_baseline)
        for res in results:
            base = baseline_cases.get(res.case)
            if not base:
                continue
            base_cov = float(base.get("coverage", 0.0))
            if base_cov - res.coverage > regression_threshold:
                regressions.append(
                    f"{res.case}: coverage regressed {base_cov:.3f} -> {res.coverage:.3f}"
                )
            if "must_mention_hit_rate" in base:
                base_hit = float(base["must_mention_hit_rate"])
                if base_hit - res.must_mention_hit_rate > regression_threshold:
                    regressions.append(
                        f"{res.case}: must_mention_hit_rate regressed {base_hit:.3f} -> {res.must_mention_hit_rate:.3f}"
                    )
            if base.get("status") == "pass" and res.status != "pass":
                regressions.append(f"{res.case}: status regressed pass -> {res.status}")

    passed = sum(1 for r in results if r.status == "pass")
    failed = sum(1 for r in results if r.status == "fail")
    missed = sum(1 for r in results if r.status == "miss")
    errors = sum(1 for r in results if r.status == "error")
    avg_cov = round(sum(r.coverage for r in results) / len(results), 4) if results else 0.0
    ok = bool(results) and failed == 0 and missed == 0 and errors == 0 and not regressions

    return ReplaySuiteReport(
        ok=ok,
        mode=mode,  # type: ignore[arg-type]
        total=len(results),
        passed=passed,
        failed=failed,
        missed=missed,
        errors=errors,
        avg_coverage=avg_cov,
        regression_threshold=regression_threshold,
        baseline_path=baseline_str,
        regressions=regressions,
        results=results,
    )
