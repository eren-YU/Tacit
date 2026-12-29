"""Strict Pydantic v2 schemas for Tacit v2.1 Folios, Chronicler chapters, and Crystallizations."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, Field


def _normalize_track_key(v: Any) -> str:
    if not isinstance(v, str):
        raise ValueError("track must be a string")
    cleaned = v.strip().upper()
    if not cleaned:
        raise ValueError("track must be a non-empty string")
    return cleaned


TrackKey = Annotated[str, BeforeValidator(_normalize_track_key)]
GraphicKind = Literal[
    "gates",
    "pulses",
    "funnel",
    "scale",
    "drop",
    "ramp",
    "scatter",
    "branches",
    "stamps",
    "deck",
    "slash",
    "merge",
    "gap",
    "diff",
    "breaker",
    "sync",
    "lock",
]

_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
_WEEKDAYS = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")


class ApiKeyRequiredError(RuntimeError):
    """Raised whenever Folio compilation or crystallization is attempted without a real LLM API Key."""

    code = "API_KEY_REQUIRED"


class ProofLineV2(BaseModel):
    t: Literal["add", "del", "key", "dim"] = "dim"
    s: str


class DayStatV2(BaseModel):
    v: str
    k: str


class FolioTileV2(BaseModel):
    id: str
    track: TrackKey = "ENGINEERING"
    timeSpan: str = ""
    title: str = Field(..., min_length=1, max_length=40)
    metric: str = ""
    summary: str = Field(..., min_length=2, max_length=240)
    gfx: GraphicKind = "gates"
    origin: str = ""
    pivot: str = ""
    outcome: str = ""
    proofFile: str = ""
    evidenceIds: list[str] = Field(default_factory=list)
    narrative: list[str] = Field(..., min_length=1, max_length=8)
    tacitLaw: str = ""
    proofLines: list[ProofLineV2] = Field(default_factory=list, max_length=16)
    resumeCmd: str = ""
    starText: str = ""


class FolioDayV2(BaseModel):
    schemaVersion: int = 2
    id: str  # YYYY-MM-DD
    shortDate: str = ""
    displayDate: str = ""
    weekday: str = ""
    shippedLabel: str = ""
    flowLabel: str = ""
    dayThesis: str = Field(..., min_length=2, max_length=240)
    headline: str = Field(..., min_length=2, max_length=80)
    dayOverview: str = Field(..., min_length=4, max_length=1200)
    dayStats: list[DayStatV2] = Field(default_factory=list)
    openLoops: list[str] = Field(default_factory=list)
    nextFirstCut: str = ""
    spectrum: list[list[Any]] = Field(default_factory=list)
    tiles: list[FolioTileV2] = Field(default_factory=list)
    userEdited: bool = False
    bundleSha256: str = ""
    compiledModel: str = ""
    compiledProvider: str = ""
    compiledAt: str = ""
    headRev: str = ""
    ledgerState: str = ""
    evidence: dict[str, Any] = Field(default_factory=dict)


class CrystallizeReportV2(BaseModel):
    windowLabel: str
    weekly: str
    star: str
    compiledModel: str = ""
    compiledProvider: str = ""
    compiledAt: str = ""
    daysCovered: list[str] = Field(default_factory=list)


class BundleManifestSummary(BaseModel):
    schema_name: str = Field(default="TacitBundleV2", alias="schema")
    schema_version: int = 3
    day: str
    bundle_sha256: str
    day_root: str = ""
    ledger_state: str = ""
    tier_a_count: int = 0
    tier_b_count: int = 0
    tier_c_count: int = 0
    total_clean_events: int = 0
    filtered_stats: dict[str, int] = Field(default_factory=dict)
    projects: list[str] = Field(default_factory=list)
    sources: dict[str, int] = Field(default_factory=dict)
    spectrum: list[list[Any]] = Field(default_factory=list)
    flow_minutes: int = 0
    updated_at: str = ""
    bundle_dir: str = ""

    model_config = {"populate_by_name": True}


def format_day_labels(day_str: str) -> dict[str, str]:
    """Format YYYY-MM-DD into archival short/display/weekday masthead labels."""
    try:
        dt = datetime.strptime(day_str, "%Y-%m-%d")
        return {
            "shortDate": f"{dt.month:02d}.{dt.day:02d}",
            "displayDate": f"{_MONTHS[dt.month - 1]} {dt.day:02d}",
            "weekday": _WEEKDAYS[dt.weekday()],
        }
    except ValueError:
        return {"shortDate": day_str[-5:].replace("-", "."), "displayDate": day_str, "weekday": ""}
