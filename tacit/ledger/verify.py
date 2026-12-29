"""End-to-end cryptographic verification for the Tacit ledger, bundles, objects, and folios."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from tacit.core.config import LedgerConfig, load_config
from tacit.ledger.gitops import verify_git_signatures
from tacit.ledger.hashing import day_root, folio_digest
from tacit.ledger.seal import _resolve_storage

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SEALED_STATES = frozenset({"sealed", "amended"})


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def verify_ledger(
    db: Any,
    *,
    days: int | None = 30,
    day: str | None = None,
    verify_all: bool = False,
    deep: bool = False,
    cfg: LedgerConfig | None = None,
) -> dict[str, Any]:
    """Verify hash-chain integrity, day roots, folio HEADs, evidence IDs, signatures, and OTS files."""
    eff_cfg = cfg if cfg is not None else load_config().ledger
    store, ledger_chain, bundles_dir, _folios_dir = _resolve_storage(db)

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    # (1) Verify hash-chained ledger log.
    for chain_err in ledger_chain.verify_chain():
        errors.append(
            {
                "scope": "chain",
                "code": str(chain_err.get("code") or "chain_error"),
                "message": str(chain_err.get("message") or "Chain verification failed"),
                "seq": chain_err.get("seq"),
            }
        )

    # Determine target day list.
    if day is not None:
        clean_day = day.strip()[:10]
        target_days = [clean_day] if clean_day else []
    else:
        with db._lock, db._conn() as conn:
            rev_days = {str(r[0]) for r in conn.execute("SELECT DISTINCT day FROM bundle_revisions").fetchall()}
            sub_days = {str(r[0]) for r in conn.execute("SELECT DISTINCT day FROM substrate_bundles").fetchall()}
            fol_days = {str(r[0]) for r in conn.execute("SELECT DISTINCT day FROM folios_v2").fetchall()}
        chain_days = {str(e.get("day") or "") for e in ledger_chain.read_entries()}
        all_days = sorted(d for d in (rev_days | sub_days | fol_days | chain_days) if _DAY_RE.match(d))
        if not verify_all and days is not None:
            cap = max(0, int(days))
            target_days = sorted(all_days[-cap:]) if cap > 0 else []
        else:
            target_days = all_days

    day_reports: list[dict[str, Any]] = []
    for d in target_days:
        day_errors: list[dict[str, Any]] = []
        day_warnings: list[dict[str, Any]] = []

        with db._lock, db._conn() as conn:
            b_row = conn.execute(
                """
                SELECT rev_id, op, state, counts_json
                FROM bundle_revisions
                WHERE day = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """,
                (d,),
            ).fetchone()
            folio_row = conn.execute(
                "SELECT folio_json, head_rev FROM folios_v2 WHERE day = ?",
                (d,),
            ).fetchone()

            state = str(b_row["state"]) if b_row is not None else ""
            rev_id = str(b_row["rev_id"]) if b_row is not None else ""
            rev_op = str(b_row["op"]) if b_row is not None else ""

            # (7) Purged days are cleanly reported without treating missing data as tampering.
            if state == "purged":
                day_reports.append(
                    {
                        "day": d,
                        "state": "purged",
                        "ok": True,
                        "purged": True,
                        "errors": [],
                        "warnings": [],
                    }
                )
                continue

            # (2) Day root consistency against bundles/<day>/ (and ObjectStore when deep=True).
            day_dir = bundles_dir / d
            if b_row is not None:
                if day_dir.is_dir():
                    proofs = _read_json(day_dir / "proofs.json", [])
                    decisions = _read_json(day_dir / "decisions.json", [])
                    open_leads = _read_json(day_dir / "open_leads.json", [])
                    filtered = _read_json(day_dir / "filtered.json", [])
                    manifest = _read_json(day_dir / "manifest.json", {})
                    if not isinstance(proofs, list):
                        proofs = []
                    if not isinstance(decisions, list):
                        decisions = []
                    if not isinstance(open_leads, list):
                        open_leads = []
                    if not isinstance(filtered, list):
                        filtered = []
                    if not isinstance(manifest, dict):
                        manifest = {}

                    curation = db.get_day_curation(d)
                    computed_root = day_root(
                        d,
                        {"A": proofs, "B": decisions, "C": open_leads},
                        curation,
                        filtered,
                    )
                    manifest_root = str(manifest.get("day_root") or "")
                    is_legacy_build = rev_op == "build" and not manifest_root and state not in _SEALED_STATES

                    if computed_root != rev_id:
                        if is_legacy_build:
                            day_warnings.append(
                                {
                                    "day": d,
                                    "code": "legacy_unsealed_root",
                                    "message": "Pre-v3.2 unsealed bundle revision uses legacy root hash.",
                                }
                            )
                        else:
                            day_errors.append(
                                {
                                    "day": d,
                                    "code": "day_root_mismatch",
                                    "message": f"Day root mismatch for {d}: recorded={rev_id[:12]} computed={computed_root[:12]}",
                                }
                            )
                    elif manifest_root and manifest_root != rev_id:
                        day_errors.append(
                            {
                                "day": d,
                                "code": "manifest_root_mismatch",
                                "message": f"manifest.json day_root disagrees with bundle_revisions for {d}",
                            }
                        )
                elif state in _SEALED_STATES:
                    day_errors.append(
                        {
                            "day": d,
                            "code": "bundle_missing",
                            "message": f"Sealed day {d} is missing bundle directory {day_dir}",
                        }
                    )

                if state in _SEALED_STATES:
                    chain_entry = ledger_chain.get_day_entry(d)
                    if chain_entry is not None:
                        chain_root = str(chain_entry.get("root") or "")
                        if chain_root and chain_root != rev_id:
                            day_errors.append(
                                {
                                    "day": d,
                                    "code": "chain_root_mismatch",
                                    "message": f"Chain root for {d} ({chain_root[:12]}) != bundle_revisions ({rev_id[:12]})",
                                }
                            )

                if deep:
                    ed_rows = conn.execute(
                        "SELECT event_id, tier, digest FROM event_digests WHERE rev_id = ?",
                        (rev_id,),
                    ).fetchall()
                    for ed in ed_rows:
                        d_hex = str(ed["digest"] or "")
                        if not store.verify_digest(d_hex):
                            day_errors.append(
                                {
                                    "day": d,
                                    "code": "object_corrupt_or_missing",
                                    "message": f"Object verification failed for event {ed['event_id']} ({d_hex[:12]})",
                                }
                            )

            # (3) Folio HEAD digest & day_root existence check.
            if folio_row is not None:
                head_rev = str(folio_row["head_rev"] or "")
                try:
                    folio_obj = json.loads(folio_row["folio_json"] or "{}")
                except Exception:
                    folio_obj = None

                f_rev_row = (
                    conn.execute(
                        "SELECT rev_id, day_root, evidence_json FROM folio_revisions WHERE rev_id = ?",
                        (head_rev,),
                    ).fetchone()
                    if head_rev
                    else None
                )
                is_legacy_folio = False
                if f_rev_row is not None:
                    try:
                        ev_meta = json.loads(f_rev_row["evidence_json"] or "{}")
                        is_legacy_folio = bool(isinstance(ev_meta, dict) and ev_meta.get("legacy"))
                    except Exception:
                        is_legacy_folio = False

                if not isinstance(folio_obj, dict):
                    day_errors.append(
                        {
                            "day": d,
                            "code": "folio_json_invalid",
                            "message": f"Invalid folio_json for {d}",
                        }
                    )
                elif not head_rev:
                    day_errors.append(
                        {
                            "day": d,
                            "code": "folio_head_missing",
                            "message": f"Folio for {d} has empty head_rev",
                        }
                    )
                else:
                    computed_f_rev = folio_digest(folio_obj)
                    if computed_f_rev != head_rev:
                        if is_legacy_folio:
                            day_warnings.append(
                                {
                                    "day": d,
                                    "code": "legacy_folio_rev",
                                    "message": f"Pre-v3.2 folio revision for {d} uses legacy digest schema.",
                                }
                            )
                        else:
                            day_errors.append(
                                {
                                    "day": d,
                                    "code": "folio_head_mismatch",
                                    "message": f"Folio head_rev mismatch for {d}: recorded={head_rev[:12]} computed={computed_f_rev[:12]}",
                                }
                            )

                    if f_rev_row is not None and not is_legacy_folio:
                        f_day_root = str(f_rev_row["day_root"] or "")
                        if f_day_root:
                            exists_br = conn.execute(
                                "SELECT 1 FROM bundle_revisions WHERE rev_id = ? AND day = ?",
                                (f_day_root, d),
                            ).fetchone()
                            if exists_br is None:
                                day_errors.append(
                                    {
                                        "day": d,
                                        "code": "folio_day_root_missing",
                                        "message": f"Folio for {d} references unknown day_root {f_day_root[:12]}",
                                    }
                                )

                    if deep and head_rev and not is_legacy_folio and not store.verify_digest(head_rev):
                        day_errors.append(
                            {
                                "day": d,
                                "code": "folio_object_corrupt_or_missing",
                                "message": f"Folio object missing or corrupt for {d} ({head_rev[:12]})",
                            }
                        )

                    # (4) Tile evidenceIds resolvability in event_digests (when populated for rev).
                    evidence_rev = ""
                    if f_rev_row is not None and str(f_rev_row["day_root"] or ""):
                        evidence_rev = str(f_rev_row["day_root"])
                    elif rev_id:
                        evidence_rev = rev_id

                    if evidence_rev:
                        ed_ev_rows = conn.execute(
                            "SELECT event_id, tier FROM event_digests WHERE rev_id = ?",
                            (evidence_rev,),
                        ).fetchall()
                        if ed_ev_rows:
                            valid_ev_ids = {
                                str(r["event_id"]) for r in ed_ev_rows if str(r["tier"]) != "filtered"
                            }
                            for tile in folio_obj.get("tiles") or []:
                                if not isinstance(tile, dict):
                                    continue
                                tid = str(tile.get("id") or "tile")
                                for eid in tile.get("evidenceIds") or []:
                                    if str(eid) not in valid_ev_ids:
                                        day_errors.append(
                                            {
                                                "day": d,
                                                "code": "unresolved_evidence_id",
                                                "message": f"Tile {tid} references unresolved evidenceId {eid!r}",
                                            }
                                        )

        # (6) .ots timestamp proof check when configured.
        if eff_cfg.timestamp == "ots" and state in _SEALED_STATES:
            mpath = ledger_chain.day_manifest_path(d)
            ots_path = Path(f"{mpath}.ots")
            if not ots_path.is_file():
                day_warnings.append(
                    {
                        "day": d,
                        "code": "ots_missing",
                        "message": f"Missing OpenTimestamps proof for {d}: {ots_path.name}",
                    }
                )

        errors.extend(day_errors)
        warnings.extend(day_warnings)
        day_reports.append(
            {
                "day": d,
                "state": state or "untracked",
                "ok": len(day_errors) == 0,
                "purged": False,
                "errors": day_errors,
                "warnings": day_warnings,
            }
        )

    # (5) Git commit signature verification when SSH signing is enabled.
    if eff_cfg.sign == "ssh":
        for sig in verify_git_signatures(ledger_chain.root):
            status = str(sig.get("status") or "")
            commit_short = str(sig.get("commit") or "")[:12]
            if status == "G":
                continue
            if status == "N":
                warnings.append(
                    {
                        "scope": "git",
                        "code": "git_commit_unsigned",
                        "message": f"Ledger commit {commit_short} is unsigned (status=N).",
                    }
                )
            elif status in {"B", "X", "Y", "R"}:
                errors.append(
                    {
                        "scope": "git",
                        "code": "git_signature_invalid",
                        "message": f"Ledger commit {commit_short} has invalid SSH signature (status={status}).",
                    }
                )
            else:
                warnings.append(
                    {
                        "scope": "git",
                        "code": "git_signature_unverified",
                        "message": f"Ledger commit {commit_short} signature could not be verified (status={status}).",
                    }
                )

    return {
        "ok": len(errors) == 0,
        "checked_days": len(day_reports),
        "errors": errors,
        "warnings": warnings,
        "days": day_reports,
    }
