"""Tacit v2.1 Folio schema and runtime LLM API key compiler."""

from tacit.folio.compiler import FolioLLMCompiler, test_gateway_connection
from tacit.folio.schema import (
    ApiKeyRequiredError,
    BundleManifestSummary,
    CrystallizeReportV2,
    DayStatV2,
    FolioDayV2,
    FolioTileV2,
    ProofLineV2,
    format_day_labels,
)

__all__ = [
    "ApiKeyRequiredError",
    "BundleManifestSummary",
    "CrystallizeReportV2",
    "DayStatV2",
    "FolioDayV2",
    "FolioLLMCompiler",
    "FolioTileV2",
    "ProofLineV2",
    "format_day_labels",
    "test_gateway_connection",
]
