"""Tacit configuration management with 0600 secret hygiene and TACIT_HOME isolation."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

DEFAULT_PROJECT_ROOTS: list[str] = []

DEFAULT_OBSIDIAN_VAULTS: list[str] = []

DEFAULT_ENABLED_COLLECTORS: list[str] = [
    "git",
    "claude_code",
    "codex",
    "agy",
    "inbox",
    "file_rules",
    "plugins",
]

DEFAULT_FILE_RULES: list[dict[str, Any]] = [
    {
        "id": "reports-json",
        "label": "评测与验收 JSON",
        "root": "",
        "glob": "**/reports/*.json",
        "tier": "A",
        "enabled": True,
    },
    {
        "id": "reports-md",
        "label": "技术与复盘报告 MD",
        "root": "",
        "glob": "**/reports/*.md",
        "tier": "A",
        "enabled": True,
    },
    {
        "id": "benchmarks",
        "label": "基准压测结果",
        "root": "",
        "glob": "**/benchmark*.json",
        "tier": "A",
        "enabled": True,
    },
    {
        "id": "eval-result",
        "label": "任务运行结果 result.json",
        "root": "",
        "glob": "**/result.json",
        "tier": "A",
        "enabled": True,
    },
]

DEFAULT_WORKSPACE_PARENTS = [
    "~/Projects",
    "~/Documents/Projects",
    "~/Documents/mvp",
    "~/workspace",
    "~/code",
    "~/dev",
]

DEFAULT_SILENT_FILTER_KEYWORDS = [
    "valorant",
    "league of legends",
    "dota",
    "elden ring",
    "steam",
    "ranked match",
    "mmr",
]

ENV_API_KEY_CANDIDATES = (
    "TACIT_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENAI_API_KEY",
)

DEFAULT_EXCLUDED_AGY_SESSIONS: list[str] = []

DEFAULT_EXCLUDED_CODEX_THREADS: list[str] = []

DEFAULT_SKILL_TARGETS = [
    "~/.agents/skills",
    "~/.codex/skills",
    "~/.claude/skills",
]

DEFAULT_TRACKS: list[dict[str, Any]] = [
    {
        "key": "FEATURE",
        "label": "FEATURE",
        "zh": "功能研发",
        "color": "var(--c-multi)",
        "soft": "var(--c-multi-soft)",
        "keywords": [
            "feat",
            "feature",
            "ui",
            "frontend",
            "react",
            "page",
            "component",
            "api",
            "endpoint",
            "功能",
            "界面",
        ],
    },
    {
        "key": "INFRA",
        "label": "INFRA",
        "zh": "架构底座",
        "color": "var(--c-harbor)",
        "soft": "var(--c-harbor-soft)",
        "keywords": [
            "infra",
            "db",
            "sqlite",
            "docker",
            "cache",
            "storage",
            "pipeline",
            "scheduler",
            "perf",
            "底座",
            "架构",
            "并发",
        ],
    },
    {
        "key": "QUALITY",
        "label": "QUALITY",
        "zh": "评测排障",
        "color": "var(--c-3d)",
        "soft": "var(--c-3d-soft)",
        "keywords": [
            "fix",
            "bug",
            "test",
            "pytest",
            "eval",
            "benchmark",
            "harbor",
            "verify",
            "gate",
            "评测",
            "修复",
            "排障",
        ],
    },
    {
        "key": "PRODUCT",
        "label": "PRODUCT",
        "zh": "产品商业",
        "color": "var(--c-biz)",
        "soft": "var(--c-biz-soft)",
        "keywords": [
            "pricing",
            "cost",
            "finops",
            "quote",
            "doc",
            "readme",
            "release",
            "商业",
            "报价",
            "成本",
            "文档",
        ],
    },
    {
        "key": "ENGINEERING",
        "label": "ENGINEERING",
        "zh": "通用工程",
        "color": "var(--c-eng)",
        "soft": "var(--c-eng-soft)",
        "keywords": [],
    },
]


def get_tacit_home() -> Path:
    raw = os.environ.get("TACIT_HOME", "~/.tacit")
    return Path(raw).expanduser().resolve()


def get_db_path() -> Path:
    return get_tacit_home() / "tacit.db"


def get_config_path() -> Path:
    return get_tacit_home() / "config.json"


def get_repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def get_council_packs_dir() -> Path:
    return get_repo_root() / "council-packs"


def get_user_packs_dir() -> Path:
    return get_tacit_home() / "packs"


def get_exports_dir() -> Path:
    return get_tacit_home() / "exports"


def get_sources_path() -> Path:
    return get_tacit_home() / "sources.json"


def get_inbox_dir() -> Path:
    return get_tacit_home() / "inbox"


def get_bundles_dir() -> Path:
    return get_tacit_home() / "bundles"


def get_folios_dir() -> Path:
    return get_tacit_home() / "folios"


def get_plugins_dir() -> Path:
    return get_tacit_home() / "plugins"


def get_objects_dir() -> Path:
    return get_tacit_home() / "objects"


def get_ledger_dir() -> Path:
    return get_tacit_home() / "ledger"


def get_hooks_dir() -> Path:
    return get_tacit_home() / "hooks"


def get_replay_dir() -> Path:
    return get_tacit_home() / "replay"


class LedgerConfig(BaseModel):
    seal_after_days: int = Field(default=2, ge=0, le=30)
    sign: Literal["off", "ssh"] = "off"
    timestamp: Literal["off", "ots"] = "off"
    min_evidence_coverage: float = Field(default=0.6, ge=0.0, le=1.0)
    git: Literal["auto", "off"] = "auto"


class HooksConfig(BaseModel):
    enabled: bool = True
    pretool_guard: bool = False
    min_score: float = Field(default=0.35, ge=0.0, le=1.0)
    excluded_projects: list[str] = Field(default_factory=list)
    events: list[str] = Field(default_factory=lambda: ["session", "prompt"])
    server_port: int = Field(default=7420, ge=1, le=65535)


class McpConfig(BaseModel):
    write_enabled: bool = True
    max_writes_per_session: int = Field(default=30, ge=1, le=200)


class EmbeddingConfig(BaseModel):
    provider: Literal["auto", "ollama", "openai_compatible", "gemini", "fastembed", "off"] = "auto"
    model: str = ""
    base_url: str = ""


class GatewayConfig(BaseModel):
    provider: Literal[
        "openai_compatible",
        "gemini_native",
        "anthropic_native",
        "local_cli",
        "offline",
    ] = "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    local_cli_command: str = "codex"
    model_folio: str = "gemini-2.5-flash"
    model_archaeologist: str = "gpt-4o-mini"
    model_specialist: str = "gpt-4o"
    model_red_team: str = "gpt-4o"
    concurrency: int = Field(default=4, ge=1, le=16)
    timeout_seconds: int = Field(default=90, ge=10, le=300)
    temperature: float = Field(default=0.35, ge=0.0, le=1.5)


class FocusProbeConfig(BaseModel):
    enabled: bool = False
    interval_seconds: int = Field(default=60, ge=15, le=600)
    excluded_apps: list[str] = Field(
        default_factory=lambda: ["1Password", "Keychain Access", "WeChat", "Messages", "Mail"]
    )
    capture_browser_tab_title: bool = True


class SchedulerConfig(BaseModel):
    enabled: bool = False
    tier1_minutes: int = Field(default=45, ge=5, le=240)
    tier2_hour: int = Field(default=22, ge=0, le=23)
    tier3_weekday: int = Field(default=6, ge=0, le=6)


class TrackConfigItem(BaseModel):
    key: str
    label: str
    zh: str
    color: str = "var(--c-eng)"
    soft: str = "var(--c-eng-soft)"
    keywords: list[str] = Field(default_factory=list)

    @field_validator("key")
    @classmethod
    def _validate_key(cls, v: str) -> str:
        cleaned = (v or "").strip().upper()
        if not cleaned:
            raise ValueError("Track key must not be empty")
        return cleaned


class FileRuleConfig(BaseModel):
    id: str
    label: str
    root: str = ""
    glob: str
    tier: Literal["A", "B", "C"] = "A"
    enabled: bool = True


class PrivacyExclusionWindow(BaseModel):
    id: str
    start_at: str
    end_at: str
    reason: str = ""
    created_at: str


class TacitConfig(BaseModel):
    config_version: int = 3
    timezone: str = "Asia/Shanghai"
    active_pack_id: str = "ai-native-builder"
    red_team_threshold: float = Field(default=8.8, ge=5.0, le=10.0)
    max_refinement_rounds: int = Field(default=2, ge=1, le=4)
    collection_paused: bool = False
    onboarding_completed: bool = False
    gateway: GatewayConfig = Field(default_factory=GatewayConfig)
    focus_probe: FocusProbeConfig = Field(default_factory=FocusProbeConfig)
    scheduler: SchedulerConfig = Field(default_factory=SchedulerConfig)
    project_roots: list[str] = Field(default_factory=lambda: list(DEFAULT_PROJECT_ROOTS))
    git_author_filter_enabled: bool = True
    git_author_emails: list[str] = Field(default_factory=list)
    git_author_names: list[str] = Field(default_factory=list)
    workspace_parents: list[str] = Field(default_factory=lambda: list(DEFAULT_WORKSPACE_PARENTS))
    obsidian_vaults: list[str] = Field(default_factory=lambda: list(DEFAULT_OBSIDIAN_VAULTS))
    exclude_self_repo: bool = True
    silent_filter_enabled: bool = True
    silent_filter_keywords: list[str] = Field(
        default_factory=lambda: list(DEFAULT_SILENT_FILTER_KEYWORDS)
    )
    skill_targets: list[str] = Field(default_factory=lambda: list(DEFAULT_SKILL_TARGETS))
    export_dir: str = "~/.tacit/exports"
    excluded_agy_sessions: list[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUDED_AGY_SESSIONS))
    excluded_codex_threads: list[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUDED_CODEX_THREADS))
    enable_lark_cli: bool = False
    privacy_exclusions: list[PrivacyExclusionWindow] = Field(default_factory=list)
    tracks: list[TrackConfigItem] = Field(
        default_factory=lambda: [TrackConfigItem.model_validate(t) for t in DEFAULT_TRACKS]
    )
    enabled_collectors: list[str] = Field(
        default_factory=lambda: list(DEFAULT_ENABLED_COLLECTORS)
    )
    file_rules: list[FileRuleConfig] = Field(
        default_factory=lambda: [FileRuleConfig.model_validate(r) for r in DEFAULT_FILE_RULES]
    )
    disabled_plugins: list[str] = Field(default_factory=list)
    editorial_style: Literal["press", "concise", "english"] = "press"
    custom_compile_prompt: str = ""
    auto_scan_enabled: bool = True
    auto_scan_interval_minutes: int = Field(default=30, ge=5, le=360)
    auto_compile_nightly: bool = False
    auto_compile_hour: int = Field(default=22, ge=0, le=23)
    collector_max_seconds: int = Field(default=120, ge=10, le=600)
    excerpt_max_chars: int = Field(default=4000, ge=500, le=16000)
    ledger: LedgerConfig = Field(default_factory=LedgerConfig)
    hooks: HooksConfig = Field(default_factory=HooksConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)

    def masked_dict(self) -> dict[str, Any]:
        data = self.model_dump()
        raw_key = data["gateway"]["api_key"]
        ready, key_source = resolve_gateway_readiness(self)
        data["gateway"]["has_api_key"] = ready
        data["gateway"]["key_source"] = key_source
        data["gateway"]["local_cli_command"] = self.gateway.local_cli_command
        if raw_key:
            data["gateway"]["api_key"] = (
                f"{raw_key[:4]}••••{raw_key[-4:]}" if len(raw_key) > 10 else "••••••••"
            )
        else:
            data["gateway"]["api_key"] = ""
        return data


def is_local_keyless_url(url: str) -> bool:
    """Return True iff the endpoint URL targets a loopback host suitable for keyless local LLM servers."""
    host = (urlparse((url or "").strip()).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def resolve_runtime_api_key(cfg: TacitConfig) -> tuple[str, str]:
    """Resolve runtime LLM API key from saved config or env vars without persisting env secrets."""
    cfg_key = (cfg.gateway.api_key or "").strip()
    if cfg_key and not is_masked_key(cfg_key):
        return cfg_key, "config"
    for env_name in ENV_API_KEY_CANDIDATES:
        env_val = (os.environ.get(env_name) or "").strip()
        if env_val:
            return env_val, f"env:{env_name}"
    return "", "none"


def resolve_gateway_readiness(cfg: TacitConfig) -> tuple[bool, str]:
    """Return (ready, source) for local CLI, saved/env API key, or keyless loopback OpenAI endpoint."""
    if cfg.gateway.provider == "local_cli":
        cmd = (cfg.gateway.local_cli_command or "codex").strip() or "codex"
        return (True, f"cli:{cmd}") if shutil.which(cmd) else (False, "none")
    resolved_key, key_source = resolve_runtime_api_key(cfg)
    if resolved_key:
        return True, key_source
    if cfg.gateway.provider == "openai_compatible" and is_local_keyless_url(cfg.gateway.base_url):
        return True, "local_endpoint"
    return False, "none"


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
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


def _migrate_config_dict(raw: dict[str, Any]) -> dict[str, Any]:
    data = dict(raw)
    if not isinstance(data.get("config_version"), int) or data["config_version"] < 3:
        data["config_version"] = 3
    data.setdefault("ledger", {})
    data.setdefault("hooks", {})
    data.setdefault("mcp", {})
    data.setdefault("embedding", {})
    return data


def load_config() -> TacitConfig:
    path = get_config_path()
    if not path.exists():
        cfg = TacitConfig()
        # Filter default roots to those existing on disk if creating fresh on another machine
        cfg.project_roots = [r for r in cfg.project_roots if Path(r).expanduser().exists()]
        cfg.obsidian_vaults = [v for v in cfg.obsidian_vaults if Path(v).expanduser().exists()]
        return cfg
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            raw = _migrate_config_dict(raw)
        return TacitConfig.model_validate(raw)
    except Exception:
        return TacitConfig()


def save_config(cfg: TacitConfig) -> TacitConfig:
    _write_private_json(get_config_path(), cfg.model_dump())
    return cfg


def is_masked_key(value: str) -> bool:
    return "••••" in value


def build_v2_settings_dict(cfg: TacitConfig) -> dict[str, Any]:
    """Build the masked V2Settings structure expected by the v2.2 frontend contract."""
    masked = cfg.masked_dict()
    gw = masked["gateway"]
    tracks_list = (
        [t.model_dump() for t in cfg.tracks]
        if cfg.tracks
        else [TrackConfigItem.model_validate(t).model_dump() for t in DEFAULT_TRACKS]
    )
    return {
        "timezone": cfg.timezone,
        "onboarding_completed": cfg.onboarding_completed,
        "collection_paused": cfg.collection_paused,
        "exclude_self_repo": cfg.exclude_self_repo,
        "silent_filter_enabled": cfg.silent_filter_enabled,
        "silent_filter_keywords": list(cfg.silent_filter_keywords),
        "workspace_parents": list(cfg.workspace_parents),
        "project_roots": list(cfg.project_roots),
        "obsidian_vaults": list(cfg.obsidian_vaults),
        "git_author_filter_enabled": cfg.git_author_filter_enabled,
        "git_author_emails": list(cfg.git_author_emails),
        "git_author_names": list(cfg.git_author_names),
        "auto_scan_enabled": cfg.auto_scan_enabled,
        "auto_scan_interval_minutes": cfg.auto_scan_interval_minutes,
        "auto_compile_nightly": cfg.auto_compile_nightly,
        "auto_compile_hour": cfg.auto_compile_hour,
        "tracks": tracks_list,
        "enabled_collectors": list(cfg.enabled_collectors),
        "file_rules": [r.model_dump() for r in cfg.file_rules],
        "disabled_plugins": list(cfg.disabled_plugins),
        "editorial_style": cfg.editorial_style,
        "custom_compile_prompt": cfg.custom_compile_prompt,
        "plugins_dir": str(get_plugins_dir()),
        "config_version": cfg.config_version,
        "ledger": cfg.ledger.model_dump(),
        "hooks": cfg.hooks.model_dump(),
        "mcp": cfg.mcp.model_dump(),
        "embedding": cfg.embedding.model_dump(),
        "gateway": {
            "provider": gw["provider"],
            "base_url": gw["base_url"],
            "api_key": gw["api_key"],
            "local_cli_command": cfg.gateway.local_cli_command,
            "model_folio": gw["model_folio"],
            "has_api_key": gw["has_api_key"],
            "key_source": gw["key_source"],
            "timeout_seconds": gw["timeout_seconds"],
        },
    }
