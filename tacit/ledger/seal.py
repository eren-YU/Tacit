"""Day sealing state machine, bundle/folio revision recording, purge tombstones, and status queries."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tacit.core.config import (
    LedgerConfig,
    get_bundles_dir,
    get_folios_dir,
    get_ledger_dir,
    get_objects_dir,
    get_tacit_home,
    load_config,
)
from tacit.ledger.chain import LedgerChain
from tacit.ledger.gitops import commit_ledger, git_available, ots_available, stamp_ots
from tacit.ledger.hashing import (
    day_root,
    digest,
    event_digest,
    folio_digest,
    strip_event_curation,
    strip_folio_transient,
)
from tacit.ledger.objects import ObjectStore

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SEALED_STATES = frozenset({"sealed", "amended"})
_COUNT_KEYS = ("A", "B", "C", "filtered")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sanitize_counts(counts: dict[str, Any] | None) -> dict[str, int]:
    raw = counts or {}
    out: dict[str, int] = {}
    for k in _COUNT_KEYS:
        val = raw.get(k, 0)
        if isinstance(val, bool):
            out[k] = int(val)
        elif isinstance(val, (int, float)):
            out[k] = max(0, int(val))
        else:
            try:
                out[k] = max(0, int(str(val)))
            except ValueError:
                out[k] = 0
    return out


def _resolve_storage(
    db: Any,
    objects: ObjectStore | None = None,
    chain: LedgerChain | None = None,
) -> tuple[ObjectStore, LedgerChain, Path, Path]:
    db_parent = Path(db.path).expanduser().resolve().parent
    tacit_home = get_tacit_home()
    if db_parent == tacit_home:
        bundles_dir = get_bundles_dir()
        folios_dir = get_folios_dir()
        default_objects = get_objects_dir()
        default_ledger = get_ledger_dir()
    else:
        bundles_dir = db_parent / "bundles"
        folios_dir = db_parent / "folios"
        default_objects = db_parent / "objects"
        default_ledger = db_parent / "ledger"
    store = objects if objects is not None else ObjectStore(default_objects)
    ledger_chain = chain if chain is not None else LedgerChain(default_ledger)
    return store, ledger_chain, bundles_dir, folios_dir


def _read_json_file(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp), str(path))
        os.chmod(path, 0o600)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def compute_day_state(
    day: str,
    today: str,
    seal_after_days: int,
    current_state: str = "",
) -> str:
    """Compute the lifecycle state (``open|settling|sealed|amended|purged``) for ``day``."""
    cur = (current_state or "").strip().lower()
    if cur == "purged":
        return "purged"
    if cur in _SEALED_STATES:
        return cur
    try:
        day_date = datetime.strptime(day.strip()[:10], "%Y-%m-%d").date()
        today_date = datetime.strptime(today.strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return cur or "open"
    age = (today_date - day_date).days
    if age < 0:
        return "open"
    if age >= max(0, int(seal_after_days)):
        return "sealed"
    if age == 0:
        return "open"
    return "settling"


def _latest_bundle_rev_row(conn: Any, day: str) -> Any:
    return conn.execute(
        """
        SELECT rev_id, day, parent_rev, op, state, counts_json, diff_json, created_at
        FROM bundle_revisions
        WHERE day = ?
        ORDER BY created_at DESC, rowid DESC
        LIMIT 1
        """,
        (day,),
    ).fetchone()


def record_bundle_revision(
    db: Any,
    *,
    day: str,
    day_root_hex: str,
    op: str,
    state: str,
    counts: dict[str, int] | None,
    diff_summary: dict[str, Any] | None,
    tiers: dict[str, list[dict[str, Any]]] | None,
    filtered_records: list[dict[str, Any]] | None,
    objects: ObjectStore | None = None,
    chain: LedgerChain | None = None,
    cfg: LedgerConfig | None = None,
    commit_ledger_entry: bool = False,
) -> dict[str, Any]:
    """Persist event objects, ``bundle_revisions``, ``event_digests``, and optional chain/git commit."""
    clean_day = (day or "").strip()[:10]
    if not _DAY_RE.match(clean_day):
        raise ValueError(f"Invalid YYYY-MM-DD day: {day!r}")

    eff_cfg = cfg if cfg is not None else load_config().ledger
    store, ledger_chain, _bundles_dir, _folios_dir = _resolve_storage(db, objects, chain)
    now_iso = _utc_now_iso()
    clean_counts = _sanitize_counts(counts)
    diff_dict = dict(diff_summary or {})
    clean_op = (op or "build").strip().lower()
    clean_state = (state or "open").strip().lower()

    digest_rows: list[tuple[str, str, str, str]] = []
    for tier_name, records in (tiers or {}).items():
        tier_str = str(tier_name)
        for rec in records or []:
            if not isinstance(rec, dict):
                continue
            eid = str(rec.get("event_id") or "")
            if not eid:
                continue
            canonical_rec = strip_event_curation(rec)
            ev_d = store.put(canonical_rec)
            digest_rows.append((day_root_hex, eid, tier_str, ev_d))

    for frec in filtered_records or []:
        if not isinstance(frec, dict):
            continue
        eid = str(frec.get("event_id") or "")
        if not eid:
            continue
        canonical_frec = strip_event_curation(frec)
        ev_d = store.put(canonical_frec)
        digest_rows.append((day_root_hex, eid, "filtered", ev_d))

    parent_rev = ""
    folio_head = ""
    prior_root = str(diff_dict.get("prior_root") or "")

    with db._lock, db._conn() as conn:
        existing = conn.execute(
            "SELECT rev_id, parent_rev, op, state FROM bundle_revisions WHERE rev_id = ?",
            (day_root_hex,),
        ).fetchone()
        latest_row = _latest_bundle_rev_row(conn, clean_day)
        if latest_row is not None and str(latest_row["rev_id"]) != day_root_hex:
            parent_rev = str(latest_row["rev_id"])
            if not prior_root and str(latest_row["op"]) != "purge":
                prior_root = parent_rev

        if existing is None:
            conn.execute(
                """
                INSERT INTO bundle_revisions (
                    rev_id, day, parent_rev, op, state, counts_json, diff_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    day_root_hex,
                    clean_day,
                    parent_rev,
                    clean_op,
                    clean_state,
                    json.dumps(clean_counts, ensure_ascii=False),
                    json.dumps(diff_dict, ensure_ascii=False),
                    now_iso,
                ),
            )
        else:
            parent_rev = str(existing["parent_rev"] or parent_rev)
            if str(existing["state"]) != clean_state or str(existing["op"]) != clean_op:
                conn.execute(
                    """
                    UPDATE bundle_revisions
                    SET op = ?, state = ?, counts_json = ?, diff_json = ?, created_at = ?
                    WHERE rev_id = ?
                    """,
                    (
                        clean_op,
                        clean_state,
                        json.dumps(clean_counts, ensure_ascii=False),
                        json.dumps(diff_dict, ensure_ascii=False),
                        now_iso,
                        day_root_hex,
                    ),
                )

        if digest_rows:
            conn.executemany(
                """
                INSERT OR IGNORE INTO event_digests (rev_id, event_id, tier, digest)
                VALUES (?, ?, ?, ?)
                """,
                digest_rows,
            )

        folio_row = conn.execute(
            "SELECT head_rev FROM folios_v2 WHERE day = ?",
            (clean_day,),
        ).fetchone()
        if folio_row is not None:
            folio_head = str(folio_row["head_rev"] or "")

    ledger_entry: dict[str, Any] | None = None
    manifest_path: str = ""
    git_result: dict[str, Any] | None = None
    ots_result: dict[str, Any] | None = None

    if commit_ledger_entry:
        existing_day_entry = ledger_chain.get_day_entry(clean_day)
        is_dup_seal = (
            clean_op == "seal"
            and existing_day_entry is not None
            and str(existing_day_entry.get("op")) == "seal"
            and str(existing_day_entry.get("root")) == day_root_hex
            and str(existing_day_entry.get("folio_head")) == folio_head
        )
        if is_dup_seal:
            ledger_entry = existing_day_entry
        else:
            reason = str(diff_dict.get("reason") or "")
            ledger_entry = ledger_chain.append_entry(
                op=clean_op,
                day=clean_day,
                root="" if clean_op == "purge" else day_root_hex,
                folio_head="" if clean_op == "purge" else folio_head,
                counts=clean_counts,
                prior_root=prior_root,
                reason=reason,
                at=now_iso,
            )
            mpath = ledger_chain.write_day_manifest(
                clean_day,
                {
                    "state": clean_state,
                    "op": clean_op,
                    "day_root": "" if clean_op == "purge" else day_root_hex,
                    "folio_head": "" if clean_op == "purge" else folio_head,
                    "counts": clean_counts,
                    "prior_root": prior_root,
                    "reason": reason,
                    "seq": ledger_entry["seq"],
                    "entry_hash": ledger_entry["entry_hash"],
                    "updated_at": now_iso,
                },
            )
            manifest_path = str(mpath)
            if eff_cfg.timestamp == "ots":
                ots_result = stamp_ots(mpath, eff_cfg)
            git_result = commit_ledger(
                ledger_chain.root,
                clean_op,
                clean_day,
                day_root_hex,
                eff_cfg,
            )

    return {
        "rev_id": day_root_hex,
        "day": clean_day,
        "parent_rev": parent_rev,
        "op": clean_op,
        "state": clean_state,
        "counts": clean_counts,
        "event_digests_count": len(digest_rows),
        "folio_head": folio_head,
        "ledger_entry": ledger_entry,
        "manifest_path": manifest_path,
        "git": git_result,
        "ots": ots_result,
    }


def record_folio_revision(
    db: Any,
    *,
    day: str,
    folio_payload: dict[str, Any],
    op: str,
    author_kind: str,
    author_detail: str,
    day_root_hex: str,
    prompt_digest_hex: str,
    evidence_report: dict[str, Any] | None,
    objects: ObjectStore | None = None,
    chain: LedgerChain | None = None,
    cfg: LedgerConfig | None = None,
) -> str:
    """Store a folio snapshot in ``ObjectStore``, record ``folio_revisions``, and update ``head_rev``."""
    clean_day = (day or "").strip()[:10]
    if not _DAY_RE.match(clean_day):
        raise ValueError(f"Invalid YYYY-MM-DD day: {day!r}")

    eff_cfg = cfg if cfg is not None else load_config().ledger
    store, ledger_chain, _bundles_dir, _folios_dir = _resolve_storage(db, objects, chain)
    now_iso = _utc_now_iso()

    canonical_folio = strip_folio_transient(folio_payload)
    rev_id = folio_digest(canonical_folio)
    store.put_raw(rev_id, canonical_folio)

    day_state = ""
    current_counts: dict[str, int] = {"A": 0, "B": 0, "C": 0, "filtered": 0}
    effective_root = str(day_root_hex or "")

    with db._lock, db._conn() as conn:
        folio_row = conn.execute(
            "SELECT head_rev FROM folios_v2 WHERE day = ?",
            (clean_day,),
        ).fetchone()
        parent_rev = str(folio_row["head_rev"] or "") if folio_row is not None else ""
        if parent_rev == rev_id:
            parent_rev = ""

        existing_rev = conn.execute(
            "SELECT rev_id FROM folio_revisions WHERE rev_id = ?",
            (rev_id,),
        ).fetchone()
        if existing_rev is None:
            conn.execute(
                """
                INSERT INTO folio_revisions (
                    rev_id, day, parent_rev, op, author_kind, author_detail,
                    day_root, prompt_digest, evidence_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rev_id,
                    clean_day,
                    parent_rev,
                    str(op or "compile"),
                    str(author_kind or "model"),
                    str(author_detail or ""),
                    effective_root,
                    str(prompt_digest_hex or ""),
                    json.dumps(evidence_report or {}, ensure_ascii=False),
                    now_iso,
                ),
            )

        if folio_row is not None:
            conn.execute(
                "UPDATE folios_v2 SET head_rev = ? WHERE day = ?",
                (rev_id, clean_day),
            )

        b_row = _latest_bundle_rev_row(conn, clean_day)
        if b_row is not None:
            day_state = str(b_row["state"] or "")
            if not effective_root and str(b_row["op"]) != "purge":
                effective_root = str(b_row["rev_id"] or "")
            try:
                current_counts = _sanitize_counts(json.loads(b_row["counts_json"] or "{}"))
            except Exception:
                current_counts = {"A": 0, "B": 0, "C": 0, "filtered": 0}

    if day_state in _SEALED_STATES:
        existing_entry = ledger_chain.get_day_entry(clean_day)
        already_recorded = (
            existing_entry is not None
            and str(existing_entry.get("op")) == "folio"
            and str(existing_entry.get("folio_head")) == rev_id
            and str(existing_entry.get("root")) == effective_root
        )
        if not already_recorded:
            entry = ledger_chain.append_entry(
                op="folio",
                day=clean_day,
                root=effective_root,
                folio_head=rev_id,
                counts=current_counts,
                at=now_iso,
            )
            mpath = ledger_chain.write_day_manifest(
                clean_day,
                {
                    "state": day_state,
                    "op": "folio",
                    "day_root": effective_root,
                    "folio_head": rev_id,
                    "counts": current_counts,
                    "seq": entry["seq"],
                    "entry_hash": entry["entry_hash"],
                    "updated_at": now_iso,
                },
            )
            if eff_cfg.timestamp == "ots":
                stamp_ots(mpath, eff_cfg)
            commit_ledger(ledger_chain.root, "folio", clean_day, effective_root or rev_id, eff_cfg)

    return rev_id


def seal_due_days(
    db: Any,
    cfg: LedgerConfig | None = None,
    *,
    today: str | None = None,
    target_day: str | None = None,
    reseal: bool = False,
) -> list[dict[str, Any]]:
    """Seal all eligible days (or a single ``target_day`` / ``reseal`` amend)."""
    eff_cfg = cfg if cfg is not None else load_config().ledger
    today_str = (today or datetime.now(timezone.utc).date().isoformat()).strip()[:10]
    store, ledger_chain, bundles_dir, _folios_dir = _resolve_storage(db)

    if target_day is not None:
        clean_target = target_day.strip()[:10]
        if not _DAY_RE.match(clean_target):
            raise ValueError(f"Invalid YYYY-MM-DD target_day: {target_day!r}")
        candidates = [clean_target]
    else:
        with db._lock, db._conn() as conn:
            b_days = {str(r[0]) for r in conn.execute("SELECT DISTINCT day FROM substrate_bundles").fetchall()}
            r_days = {str(r[0]) for r in conn.execute("SELECT DISTINCT day FROM bundle_revisions").fetchall()}
        candidates = sorted(d for d in (b_days | r_days) if _DAY_RE.match(d))

    results: list[dict[str, Any]] = []
    for day in candidates:
        with db._lock, db._conn() as conn:
            latest = _latest_bundle_rev_row(conn, day)
        current_state = str(latest["state"]) if latest is not None else ""
        prior_root = str(latest["rev_id"]) if (latest is not None and str(latest["op"]) != "purge") else ""
        if current_state == "purged":
            continue

        desired = compute_day_state(day, today_str, eff_cfg.seal_after_days, current_state)
        if current_state in _SEALED_STATES:
            if not reseal:
                continue
            op = "amend"
            new_state = "amended"
        else:
            if target_day is None and desired != "sealed":
                continue
            op = "seal"
            new_state = "sealed"

        day_dir = bundles_dir / day
        if not day_dir.is_dir():
            continue

        proofs = _read_json_file(day_dir / "proofs.json", [])
        decisions = _read_json_file(day_dir / "decisions.json", [])
        open_leads = _read_json_file(day_dir / "open_leads.json", [])
        filtered = _read_json_file(day_dir / "filtered.json", [])
        manifest = _read_json_file(day_dir / "manifest.json", {})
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

        tiers = {"A": proofs, "B": decisions, "C": open_leads}
        curation = db.get_day_curation(day)
        new_root = day_root(day, tiers, curation, filtered)
        counts = {
            "A": len(proofs),
            "B": len(decisions),
            "C": len(open_leads),
            "filtered": len(filtered),
        }
        diff_summary: dict[str, Any] = {
            "prior_root": prior_root,
            "changed": bool(prior_root and prior_root != new_root),
            "sealed_at": _utc_now_iso(),
        }

        manifest["day"] = day
        manifest["day_root"] = new_root
        manifest["ledger_state"] = new_state
        manifest["updated_at"] = diff_summary["sealed_at"]
        _write_private_json(day_dir / "manifest.json", manifest)
        bundle_sha = str(manifest.get("bundle_sha256") or "")
        if hasattr(db, "upsert_substrate_bundle"):
            db.upsert_substrate_bundle(day, bundle_sha, manifest, diff_summary["sealed_at"])

        rec = record_bundle_revision(
            db,
            day=day,
            day_root_hex=new_root,
            op=op,
            state=new_state,
            counts=counts,
            diff_summary=diff_summary,
            tiers=tiers,
            filtered_records=filtered,
            objects=store,
            chain=ledger_chain,
            cfg=eff_cfg,
            commit_ledger_entry=True,
        )
        results.append(rec)

    return results


def purge_day_objects_and_tombstone(
    db: Any,
    start_day: str,
    end_day: str,
    *,
    reason: str = "user_incinerate",
    objects: ObjectStore | None = None,
    chain: LedgerChain | None = None,
    cfg: LedgerConfig | None = None,
) -> dict[str, Any]:
    """Delete unreferenced content-addressed objects in ``[start_day, end_day]`` and record tombstones."""
    s_day = start_day.strip()[:10]
    e_day = end_day.strip()[:10]
    if not (_DAY_RE.match(s_day) and _DAY_RE.match(e_day)):
        raise ValueError(f"Invalid purge day range: {start_day!r}..{end_day!r}")
    if s_day > e_day:
        s_day, e_day = e_day, s_day

    eff_cfg = cfg if cfg is not None else load_config().ledger
    store, ledger_chain, _bundles_dir, _folios_dir = _resolve_storage(db, objects, chain)
    now_iso = _utc_now_iso()
    clean_reason = (reason or "user_incinerate").strip()[:120]

    with db._lock, db._conn() as conn:
        b_rows = conn.execute(
            "SELECT rev_id, day, op FROM bundle_revisions WHERE day >= ? AND day <= ?",
            (s_day, e_day),
        ).fetchall()
        f_rows = conn.execute(
            "SELECT rev_id, day FROM folio_revisions WHERE day >= ? AND day <= ?",
            (s_day, e_day),
        ).fetchall()
        sub_days = {
            str(r[0])
            for r in conn.execute(
                "SELECT DISTINCT day FROM substrate_bundles WHERE day >= ? AND day <= ?",
                (s_day, e_day),
            ).fetchall()
        }

        chain_days = {
            str(e.get("day") or "")
            for e in ledger_chain.read_entries()
            if s_day <= str(e.get("day") or "") <= e_day
        }
        affected_days = sorted(
            {str(r["day"]) for r in b_rows}
            | {str(r["day"]) for r in f_rows}
            | sub_days
            | chain_days
        )
        purged_bundle_revs = sorted({str(r["rev_id"]) for r in b_rows})
        candidate_digests: set[str] = {str(r["rev_id"]) for r in f_rows if r["rev_id"]}

        for i in range(0, len(purged_bundle_revs), 400):
            chunk = purged_bundle_revs[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            d_rows = conn.execute(
                f"SELECT DISTINCT digest FROM event_digests WHERE rev_id IN ({ph})",
                chunk,
            ).fetchall()
            candidate_digests.update(str(r[0]) for r in d_rows if r[0])

        referenced_outside: set[str] = set()
        ext_ed = conn.execute(
            """
            SELECT DISTINCT ed.digest
            FROM event_digests ed
            JOIN bundle_revisions br ON br.rev_id = ed.rev_id
            WHERE (br.day < ? OR br.day > ?) AND br.op != 'purge'
            """,
            (s_day, e_day),
        ).fetchall()
        referenced_outside.update(str(r[0]) for r in ext_ed if r[0])

        ext_fr = conn.execute(
            "SELECT DISTINCT rev_id FROM folio_revisions WHERE day < ? OR day > ?",
            (s_day, e_day),
        ).fetchall()
        referenced_outside.update(str(r[0]) for r in ext_fr if r[0])

        ev_digests_deleted = 0
        for i in range(0, len(purged_bundle_revs), 400):
            chunk = purged_bundle_revs[i : i + 400]
            ph = ",".join("?" for _ in chunk)
            cur = conn.execute(
                f"DELETE FROM event_digests WHERE rev_id IN ({ph})",
                chunk,
            )
            ev_digests_deleted += int(cur.rowcount)

        tombstones: list[dict[str, Any]] = []
        pending_chain_writes: list[tuple[str, str, str]] = []
        zero_counts = {"A": 0, "B": 0, "C": 0, "filtered": 0}
        for day in affected_days:
            prior_row = conn.execute(
                """
                SELECT rev_id FROM bundle_revisions
                WHERE day = ? AND op != 'purge'
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """,
                (day,),
            ).fetchone()
            prior_root = str(prior_row["rev_id"]) if prior_row is not None else ""
            if not prior_root:
                chain_prev = ledger_chain.get_day_entry(day)
                if chain_prev is not None:
                    prior_root = str(chain_prev.get("root") or chain_prev.get("prior_root") or "")

            tombstone_id = digest(
                {
                    "schema": "tacit.purge/1",
                    "day": day,
                    "prior_root": prior_root,
                    "reason": clean_reason,
                    "at": now_iso,
                }
            )
            diff_obj = {"prior_root": prior_root, "reason": clean_reason}
            conn.execute(
                """
                INSERT OR REPLACE INTO bundle_revisions (
                    rev_id, day, parent_rev, op, state, counts_json, diff_json, created_at
                ) VALUES (?, ?, ?, 'purge', 'purged', ?, ?, ?)
                """,
                (
                    tombstone_id,
                    day,
                    prior_root,
                    json.dumps(zero_counts),
                    json.dumps(diff_obj, ensure_ascii=False),
                    now_iso,
                ),
            )
            pending_chain_writes.append((day, tombstone_id, prior_root))

    for day, tombstone_id, prior_root in pending_chain_writes:
        entry = ledger_chain.append_entry(
            op="purge",
            day=day,
            root="",
            folio_head="",
            counts=zero_counts,
            prior_root=prior_root,
            reason=clean_reason,
            at=now_iso,
        )
        ledger_chain.write_day_manifest(
            day,
            {
                "state": "purged",
                "op": "purge",
                "day_root": "",
                "folio_head": "",
                "counts": zero_counts,
                "prior_root": prior_root,
                "reason": clean_reason,
                "seq": entry["seq"],
                "entry_hash": entry["entry_hash"],
                "updated_at": now_iso,
            },
        )
        tombstones.append(
            {
                "day": day,
                "rev_id": tombstone_id,
                "prior_root": prior_root,
                "entry_hash": entry["entry_hash"],
            }
        )

    deletable = sorted(candidate_digests - referenced_outside)
    objects_deleted = 0
    for d_hex in deletable:
        if store.delete(d_hex):
            objects_deleted += 1

    git_res: dict[str, Any] | None = None
    if tombstones:
        label = s_day if s_day == e_day else f"{s_day}..{e_day}"
        git_res = commit_ledger(
            ledger_chain.root,
            "purge",
            label,
            tombstones[-1]["rev_id"],
            eff_cfg,
        )

    return {
        "days": affected_days,
        "objects_deleted": objects_deleted,
        "objects_retained_shared": len(candidate_digests & referenced_outside),
        "event_digests_deleted": ev_digests_deleted,
        "tombstones": tombstones,
        "git": git_res,
    }


def get_ledger_status(db: Any, cfg: LedgerConfig | None = None) -> dict[str, Any]:
    """Return ledger state counts, per-day state map, latest chain entries, and git/sign/ots status."""
    eff_cfg = cfg if cfg is not None else load_config().ledger
    _store, ledger_chain, _bundles_dir, _folios_dir = _resolve_storage(db)
    today_str = datetime.now(timezone.utc).date().isoformat()

    day_states: dict[str, str] = {}
    with db._lock, db._conn() as conn:
        rev_rows = conn.execute(
            """
            SELECT day, state FROM bundle_revisions
            ORDER BY created_at ASC, rowid ASC
            """
        ).fetchall()
        for r in rev_rows:
            day_states[str(r["day"])] = str(r["state"])

        bundle_days = [
            str(r[0])
            for r in conn.execute("SELECT DISTINCT day FROM substrate_bundles ORDER BY day ASC").fetchall()
        ]
    for d in bundle_days:
        if d not in day_states:
            day_states[d] = compute_day_state(d, today_str, eff_cfg.seal_after_days, "")

    counts_by_state: dict[str, int] = {
        "open": 0,
        "settling": 0,
        "sealed": 0,
        "amended": 0,
        "purged": 0,
    }
    for st in day_states.values():
        counts_by_state[st] = counts_by_state.get(st, 0) + 1

    all_entries = ledger_chain.read_entries()
    entries = all_entries[-20:]
    return {
        "counts_by_state": counts_by_state,
        "total_days": len(day_states),
        "states": dict(sorted(day_states.items(), reverse=True)),
        "latest_entries": entries,
        "chain_length": len(all_entries),
        "git": {
            "mode": eff_cfg.git,
            "available": git_available(),
            "initialized": (ledger_chain.root / ".git").exists(),
            "sign": eff_cfg.sign,
            "timestamp": eff_cfg.timestamp,
            "ots_available": ots_available(),
        },
        "seal_after_days": eff_cfg.seal_after_days,
        "min_evidence_coverage": eff_cfg.min_evidence_coverage,
    }


def get_folio_revisions(db: Any, day: str) -> list[dict[str, Any]]:
    """List recorded folio revisions for ``day`` ordered newest-first."""
    clean_day = (day or "").strip()[:10]
    with db._lock, db._conn() as conn:
        head_row = conn.execute(
            "SELECT head_rev FROM folios_v2 WHERE day = ?",
            (clean_day,),
        ).fetchone()
        head_rev = str(head_row["head_rev"] or "") if head_row is not None else ""
        rows = conn.execute(
            """
            SELECT rev_id, day, parent_rev, op, author_kind, author_detail,
                   day_root, prompt_digest, evidence_json, created_at
            FROM folio_revisions
            WHERE day = ?
            ORDER BY created_at DESC, rowid DESC
            """,
            (clean_day,),
        ).fetchall()

    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            evidence = json.loads(r["evidence_json"] or "{}")
        except Exception:
            evidence = {}
        rev_id = str(r["rev_id"])
        out.append(
            {
                "rev_id": rev_id,
                "day": str(r["day"]),
                "parent_rev": str(r["parent_rev"]),
                "op": str(r["op"]),
                "author_kind": str(r["author_kind"]),
                "author_detail": str(r["author_detail"]),
                "day_root": str(r["day_root"]),
                "prompt_digest": str(r["prompt_digest"]),
                "evidence": evidence if isinstance(evidence, dict) else {},
                "created_at": str(r["created_at"]),
                "is_head": rev_id == head_rev,
            }
        )
    return out


def get_folio_revision_detail(db: Any, day: str, rev_id: str) -> dict[str, Any] | None:
    """Load metadata and folio payload for ``(day, rev_id)`` from ``ObjectStore`` or ``folios_v2``."""
    clean_day = (day or "").strip()[:10]
    clean_rev = (rev_id or "").strip().lower()
    store, _ledger_chain, _bundles_dir, _folios_dir = _resolve_storage(db)

    with db._lock, db._conn() as conn:
        row = conn.execute(
            """
            SELECT rev_id, day, parent_rev, op, author_kind, author_detail,
                   day_root, prompt_digest, evidence_json, created_at
            FROM folio_revisions
            WHERE day = ? AND rev_id = ?
            """,
            (clean_day, clean_rev),
        ).fetchone()
        head_row = conn.execute(
            "SELECT head_rev, folio_json FROM folios_v2 WHERE day = ?",
            (clean_day,),
        ).fetchone()

    if row is None:
        return None

    payload = store.get(clean_rev)
    object_present = payload is not None
    if payload is None and head_row is not None:
        try:
            cur_folio = json.loads(head_row["folio_json"] or "{}")
        except Exception:
            cur_folio = None
        if isinstance(cur_folio, dict):
            if str(head_row["head_rev"] or "") == clean_rev or folio_digest(cur_folio) == clean_rev:
                payload = cur_folio

    try:
        evidence = json.loads(row["evidence_json"] or "{}")
    except Exception:
        evidence = {}

    return {
        "rev_id": str(row["rev_id"]),
        "day": str(row["day"]),
        "parent_rev": str(row["parent_rev"]),
        "op": str(row["op"]),
        "author_kind": str(row["author_kind"]),
        "author_detail": str(row["author_detail"]),
        "day_root": str(row["day_root"]),
        "prompt_digest": str(row["prompt_digest"]),
        "evidence": evidence if isinstance(evidence, dict) else {},
        "created_at": str(row["created_at"]),
        "object_present": object_present,
        "folio": payload if isinstance(payload, dict) else None,
    }


def restore_folio_revision(
    db: Any,
    day: str,
    rev_id: str,
    cfg: LedgerConfig | None = None,
) -> dict[str, Any]:
    """Restore ``folios_v2`` for ``day`` to the exact snapshot stored under ``rev_id``."""
    clean_day = (day or "").strip()[:10]
    clean_rev = (rev_id or "").strip().lower()
    detail = get_folio_revision_detail(db, clean_day, clean_rev)
    if detail is None or not isinstance(detail.get("folio"), dict):
        raise ValueError(f"Folio revision not found or object unavailable: {clean_day}@{clean_rev}")

    eff_cfg = cfg if cfg is not None else load_config().ledger
    store, ledger_chain, _bundles_dir, folios_dir = _resolve_storage(db)
    restored = strip_folio_transient(detail["folio"])
    now_iso = _utc_now_iso()

    bundle_sha = str(restored.get("bundleSha256") or "")
    model = str(restored.get("compiledModel") or "restore")
    provider = str(restored.get("compiledProvider") or "local")
    db.upsert_folio_v2(clean_day, bundle_sha, model, provider, restored, now_iso)

    _write_private_json(folios_dir / f"{clean_day}.json", restored)

    new_rev = record_folio_revision(
        db,
        day=clean_day,
        folio_payload=restored,
        op="restore",
        author_kind="user",
        author_detail=f"restore:{clean_rev[:12]}",
        day_root_hex=str(detail.get("day_root") or ""),
        prompt_digest_hex=str(detail.get("prompt_digest") or ""),
        evidence_report=detail.get("evidence") if isinstance(detail.get("evidence"), dict) else {},
        objects=store,
        chain=ledger_chain,
        cfg=eff_cfg,
    )
    return {
        "day": clean_day,
        "rev_id": new_rev,
        "restored_from": clean_rev,
        "folio": restored,
    }
