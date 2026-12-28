"""Tacit multi-agent council engine: packs, LLM gateways, verifiers, taste memory, and pipeline."""

from tacit.council.gateway import (
    BaseLLMGateway,
    GatewayResponse,
    LocalCLIGateway,
    OfflineStructuralGateway,
    OpenAICompatibleGateway,
    create_gateway,
    extract_json_block,
)
from tacit.council.packs import get_pack, list_packs, save_custom_pack
from tacit.council.pipeline import CouncilPipeline
from tacit.council.taste_memory import (
    create_rule_from_dismiss,
    evaluate_taste_penalties,
    format_taste_constitution,
)
from tacit.council.verifier import SLOP_TERMS, verify_proposal_grounding

__all__ = [
    "BaseLLMGateway",
    "CouncilPipeline",
    "GatewayResponse",
    "LocalCLIGateway",
    "OfflineStructuralGateway",
    "OpenAICompatibleGateway",
    "SLOP_TERMS",
    "create_gateway",
    "create_rule_from_dismiss",
    "evaluate_taste_penalties",
    "extract_json_block",
    "format_taste_constitution",
    "get_pack",
    "list_packs",
    "save_custom_pack",
    "verify_proposal_grounding",
]
