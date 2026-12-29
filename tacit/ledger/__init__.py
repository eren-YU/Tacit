"""Tacit v3.2.0 Verifiable Ledger: RFC 8785 hashing, object store, hash chain, git/OTS, seal, verify, backup."""

from __future__ import annotations

from tacit.ledger.backup import BACKUP_SCHEMA, create_backup, restore_backup
from tacit.ledger.chain import (
    CHAIN_SCHEMA,
    DAY_MANIFEST_SCHEMA,
    VALID_CHAIN_OPS,
    LedgerChain,
)
from tacit.ledger.gitops import (
    commit_ledger,
    ensure_ledger_repo,
    git_available,
    ots_available,
    stamp_ots,
    upgrade_ots_files,
    verify_git_signatures,
)
from tacit.ledger.hashing import (
    DAY_ROOT_SCHEMA,
    FOLIO_TRANSIENT_KEYS,
    PROMPT_SCHEMA,
    canonical_bytes,
    day_root,
    digest,
    event_digest,
    folio_digest,
    normalize_for_jcs,
    prompt_digest,
    strip_event_curation,
    strip_folio_transient,
    validate_evidence,
)
from tacit.ledger.objects import ObjectStore
from tacit.ledger.seal import (
    compute_day_state,
    get_folio_revision_detail,
    get_folio_revisions,
    get_ledger_status,
    purge_day_objects_and_tombstone,
    record_bundle_revision,
    record_folio_revision,
    restore_folio_revision,
    seal_due_days,
)
from tacit.ledger.verify import verify_ledger

__all__ = [
    "BACKUP_SCHEMA",
    "CHAIN_SCHEMA",
    "DAY_MANIFEST_SCHEMA",
    "DAY_ROOT_SCHEMA",
    "FOLIO_TRANSIENT_KEYS",
    "PROMPT_SCHEMA",
    "VALID_CHAIN_OPS",
    "LedgerChain",
    "ObjectStore",
    "canonical_bytes",
    "commit_ledger",
    "compute_day_state",
    "create_backup",
    "day_root",
    "digest",
    "ensure_ledger_repo",
    "event_digest",
    "folio_digest",
    "get_folio_revision_detail",
    "get_folio_revisions",
    "get_ledger_status",
    "git_available",
    "normalize_for_jcs",
    "ots_available",
    "prompt_digest",
    "purge_day_objects_and_tombstone",
    "record_bundle_revision",
    "record_folio_revision",
    "restore_backup",
    "restore_folio_revision",
    "seal_due_days",
    "stamp_ots",
    "strip_event_curation",
    "strip_folio_transient",
    "upgrade_ots_files",
    "validate_evidence",
    "verify_git_signatures",
    "verify_ledger",
]
