# Tacit v3.2.0

**Agent 时代个人工作的可信记忆层**  
*Local-first verifiable memory layer for personal work & coding agents.*

Tacit runs locally on your machine to capture your own engineering traces, organize them into structured daily records and reusable project memory, verify every sealed day with a cryptographic hash chain, and feed relevant knowledge back into coding agents—without cloud lock-in.

---

## Three Core Promises

| Promise | What It Means | How Tacit Delivers It |
| --- | --- | --- |
| **真（可验证）** | Every record can be audited and traced back to raw evidence | RFC 8785 (JCS) canonical hashing, `day_root` digests, content-addressed `objects/`, append-only `chain.jsonl`, optional Git commits / SSH signing / OpenTimestamps proofs, and **sealed + traceable revisions** |
| **用（被 Agent 实际使用）** | Memory participates in real coding sessions instead of sitting in notes | Stdlib-only `tacit-hook` (<150ms target), official `mcp` **FastMCP** stdio server with candidate-only writeback, passive `skill_invoked` tracking, and local compound metrics |
| **长（十年后仍可读）** | Your work history survives tool churn and vendor shutdowns | Local-first SQLite + plain JSON/JSONL/Markdown files under `~/.tacit/`, consistent `backup`/`restore` archives, zero mandatory cloud services, and MIT license |

---

## Quickstart

Launch Tacit in one command—**zero clone, zero Node.js, zero manual config editing**:

```bash
# 1-line zero-clone launch (starts user-space daemon + opens Web UI)
uvx --from git+https://github.com/eren-YU/Tacit tacit

# Or install permanently as a local CLI tool:
uv tool install git+https://github.com/eren-YU/Tacit
# (Alternative: pipx install git+https://github.com/eren-YU/Tacit)
```

Optional feature extras declared in `pyproject.toml`:

```bash
pip install -e ".[semantic]"        # sqlite-vec hybrid vector search
pip install -e ".[semantic-local]"  # sqlite-vec + fastembed local embeddings
pip install -e ".[timestamp]"       # OpenTimestamps client (`ots`)
pip install -e ".[dev]"             # pytest + pytest-asyncio
```

Running bare `tacit` starts (or reuses) a user-space background daemon (`~/.tacit/server.json` and `~/.tacit/logs/server.log`, mode `0600`—never touches `launchd` or `systemd`) and opens the Web UI. On first launch, the Welcome Flow (`/welcome`) discovers local workspaces, pre-fills your Git author identity for multi-author filtering, detects local coding agents (`claude`, `codex`, `antigravity`, `cursor`, `gh`), and lets you pick a local CLI login, keyless local Ollama / LM Studio endpoint, API-key provider, or offline-only mode.

### Open HTTP Ingestion (`POST /api/v2/ingest`)

Push notes, CI markers, or external hook events straight into today's live substrate (redacted automatically and preserved across rescans):

```bash
curl -X POST http://127.0.0.1:7420/api/v2/ingest \
  -H "Content-Type: application/json" \
  -d '{"text":"Completed API latency benchmark","project":"api","tier":"A"}'
```

---

## Architecture Overview

```mermaid
flowchart LR
    Sources["Local Traces (Git, Claude Code, Codex, AGY, File Rules, Plugins, Notes)"] --> Substrate["Daily Substrate Bundles (~/.tacit/bundles/)"]
    Substrate --> Ledger["Verifiable Ledger (JCS + day_root + objects/ + chain.jsonl)"]
    Substrate --> Knowledge["Knowledge Store (knowledge_items + Trigram FTS5 + Optional sqlite-vec RRF)"]
    Knowledge --> Hooks["tacit-hook (stdlib-only, <150ms)"]
    Knowledge --> MCP["FastMCP Server (8 read + 3 guarded write tools)"]
    Hooks --> Agents["Coding Agents (Claude Code / Codex)"]
    MCP --> Agents
    Agents -->|"candidate-only writeback & passive skill_invoked"| Metrics["Compound Metrics (Local-Only)"]
    Ledger --> UI["Web UI (/today, /memory, /archive, /settings)"]
    Knowledge --> UI
    Metrics --> UI
```

### 1. Verifiable Ledger (`tacit/ledger/`)

- **Canonical hashing (`rfc8785`)**: Normalizes JSON payloads with RFC 8785 JCS before computing SHA-256 digests and per-day `day_root` commitments.
- **Content-addressed `objects/`**: Stores canonical event and folio objects deduplicated by content digest, supporting deep re-hash verification (`tacit verify --deep`).
- **Append-only `chain.jsonl` & zero-content manifests**: Chains every sealing and revision event sequentially so tampering or missing links surface immediately.
- **Sealed + traceable revisions**: Days older than `seal_after_days` are sealed rather than silently overwritten. Amending a sealed day (`tacit seal --reseal`) or rolling back (`tacit folio restore <day> <rev>`) always appends a new revision linked to the previous HEAD, preserving full traceable history.
- **Optional Git, SSH & OpenTimestamps anchoring**:
  - `ledger.git`: `"auto"` (default) or `"off"` to maintain a local ledger Git repo.
  - `ledger.sign`: `"off"` (default) or `"ssh"` for non-interactive SSH commit signing.
  - `ledger.timestamp`: `"off"` (default) or `"ots"` to stamp proofs with OpenTimestamps when `ots` is installed.

### 2. Knowledge Store (`tacit/knowledge/`)

- **First-class `knowledge_items`**: Tracks structured engineering memory across four kinds (`dead_end`, `invariant`, `decision`, `open_loop`) with status lifecycle, belief history, audit logs, and evidence links.
- **Trigram FTS5 search**: Indexes titles, bodies, trigger terms, and project tags with SQLite FTS5 trigram tokenization plus short-token fallback for CJK and short identifiers.
- **Optional `[semantic]` `sqlite-vec` + RRF**: When `sqlite-vec` is installed (and an embedding provider such as `ollama`, `openai_compatible`, `gemini`, or `fastembed` is configured), Tacit fuses FTS5 and vector results using **Reciprocal Rank Fusion (RRF)**—and degrades cleanly to FTS-only whenever semantic deps or providers are absent.

### 3. Agent Loop (`tacit/hooks/`, `tacit/mcp/`)

- **Ultra-fast `tacit-hook` (`tacit.hooks.entry`)**: Strictly **stdlib-only** entry point with a `<150ms` latency target. CI enforces import isolation so heavy modules (`fastapi`, `pydantic`, `typer`, `rich`, `httpx`, `yaml`, `tacit.core.config`, `tacit.core.db`) are never loaded. Supports `session-start`, `prompt`, and `pretool` events for Claude Code and Codex, logging injections to `~/.tacit/hooks/injections.jsonl`.
- **Official `mcp` FastMCP stdio server (`tacit mcp`)**: Exposes **8 read-only tools** and **3 guarded write tools**:
  - *Read-only*: `tacit_search_dark_knowledge`, `tacit_query_dead_ends`, `tacit_get_morning_reentry`, `tacit_list_project_invariants`, `tacit_get_episode_context`, `tacit_get_latest_folio`, `tacit_list_tacit_laws`, `tacit_get_tomorrows_baton`.
  - *Guarded write*: `tacit_record_knowledge` (**candidate-only writeback**—never auto-promoted or hook-injected without human approval), `tacit_feedback` (`helpful` / `not_applicable` / `wrong`), and `tacit_log_note`.
- **Passive skill tracking**: Collectors automatically record `skill_invoked` events from Claude Code, Codex, and Antigravity traces so shipped skills are measured passively and stale ones can be flagged for archival.

### 4. Compound Metrics (`tacit/metrics/`)

Zero-network, local-only daily and weekly metrics measure whether memory is actually compounding:
- Injection count, AI session **coverage rate**, **reference rate**, and **helpful rate** (`helpful` / `not_applicable` / `wrong`).
- Average hook latency (`avg_latency_ms`) and injected character budget.
- Knowledge store health, recurrence tracking, and 30-day **skill usage** (`invocations_30d`, `suggest_archive_count`).

### 5. Substrate, Plugins & Replay (`tacit/substrate/`, `tacit/replay/`, `tacit/llm/`)

- **Auditable noise filtering**: Self-repo traces, cron boilerplate, and tool-call spam are separated into per-day `filtered.json` with reasons so nothing is silently lost.
- **Universal `file_rules` & local JSONL plugins (`~/.tacit/plugins/`)**: Match declarative globs or drop executable `*.py` / `*.sh` scripts invoked read-only with `TACIT_SINCE`, `TACIT_UNTIL`, and `TACIT_HOME` (15s timeout).
- **Zero-key & API-key folio compiler**: Supports local CLI logins (`claude`, `codex`, `gemini`), keyless local HTTP endpoints (Ollama / LM Studio), Anthropic, Gemini, DeepSeek, and OpenAI-compatible endpoints across `press`, `concise`, and `english` styles.
- **Deterministic replay regression (`tacit replay`)**: Cassette-backed regression suites verify schema validity, evidence coverage, invalid references, and slop signals without spending live API tokens.

---

## Web UI Overview

Prebuilt assets ship inside `tacit/_web_dist/` so no Node.js runtime is required to use the UI.

| Route | Label | Purpose |
| --- | --- | --- |
| `/today` | **今天** | Daily workbench with yesterday's baton, todo checklist, live captured events, quick note ingest, and one-click compilation |
| `/memory` | **记忆** | First-class `knowledge_items` browser, candidate review queue, FTS5/hybrid search, filters, and `/memory/:id` detail + feedback/revision history |
| `/archive` | **档案** | Week stack/river views (`/archive/week/:isoWeek`) and daily folio + raw evidence views (`/archive/day/:day`) with verification badges and revision diffs |
| `/settings` | **设置** | Eight focused sections: `compile` (编译方式), `sources` (数据源), `tracks` (分类), `automation` (自动化), `agents` (Agent 集成), `ledger` (账本), `privacy` (隐私与清理), `about` (关于) |

- **Keyboard-first**: Scoped single-key and chord shortcuts across `global`, `today`, `memory`, `archive`, `detail`, and `search` (toggleable in preferences; `Esc` closes overlays).
- **Void / Paper dual theme**: Dark `void` and light `paper` themes auto-detected from system preference and persisted locally in `localStorage`.
- **Demo mode**: Explore the full interface with clean-room specimen data (`演示模式`) before connecting local workspaces or keys.

---

## CLI Reference

### Workspace & Daily Workflow

| Command | Description |
| --- | --- |
| `tacit` | Start (or reuse) the detached user-space daemon and open the Web UI |
| `tacit start` / `tacit stop` / `tacit status` | Manage the local daemon and inspect DB counts and config paths |
| `tacit serve [--host 127.0.0.1] [--port 7420] [--open]` | Run the FastAPI server and Web UI in the foreground |
| `tacit doctor` | Run read-only environment and integration diagnostics |
| `tacit today [--rescan]` | Show yesterday's baton, today's todos, and live captured events |
| `tacit log <text> [-p <project>] [-t A\|B\|C]` | Record a redacted manual note and refresh today's bundle |
| `tacit done <number-or-todo_id>` | Mark a todo item complete |
| `tacit substrate [--days 7] [--rescan]` | Build `~/.tacit/bundles/YYYY-MM-DD/` snapshots with auditable filtering |
| `tacit compile [--days 8] [--day YYYY-MM-DD] [--force]` | Compile bundles into `FolioDayV2` entries |
| `tacit nightly` | Run nightly substrate scan and compile eligible non-edited days |
| `tacit mcp` | Start the FastMCP stdio server (8 read-only + 3 guarded write tools) |

### Verifiable Ledger & Revisions

| Command | Description |
| --- | --- |
| `tacit verify [--day YYYY-MM-DD] [--all] [--deep]` | Verify hash-chain integrity, `day_root` digests, folio HEADs, evidence IDs, signatures, and OTS proofs (use `--deep` to re-hash `objects/`) |
| `tacit seal [--day YYYY-MM-DD] [--reseal]` | Seal eligible days into the ledger; pass `--reseal` to append a new revision amending an already-sealed day |
| `tacit backup --out <path.tar.gz>` | Create a consistent snapshot backup archive of `~/.tacit/` |
| `tacit restore <archive.tar.gz>` | Safely restore a backup archive and verify the restored ledger |
| `tacit folio history <day>` | List recorded traceable folio revisions for `YYYY-MM-DD` |
| `tacit folio restore <day> <rev>` | Append a historical folio revision as the new HEAD |

### Replay Regression

| Command | Description |
| --- | --- |
| `tacit replay run [--live] [--record] [--case <substr>]` | Run the deterministic replay regression suite and print the score table |
| `tacit replay capture --day YYYY-MM-DD [--name <name>]` | Capture a local day bundle into `~/.tacit/replay/` as a private replay case |

### Agent Memory Hooks

| Command | Description |
| --- | --- |
| `tacit hooks install [--agent claude\|codex\|all] [--events session,prompt] [--dry-run]` | Idempotently install `tacit-hook` entries for Claude Code and/or Codex |
| `tacit hooks uninstall [--agent claude\|codex\|all]` | Remove `tacit-hook` entries from agent configurations |
| `tacit hooks status` | Show hook install state, kill-switch flags, 24h injections, and p95 latency |
| `tacit hooks doctor` | Run sample payloads across all 3 hook events and verify validity and latency |
| `tacit hooks preview [--project <name>] [--event session-start\|prompt\|pretool] [--prompt <text>]` | Dry-run preview of the exact `<tacit-memory>` injection without mutating state |

---

## Multi-Author Git Isolation & Privacy

- **Own-author Git filtering**: Enabled by default (`git_author_filter_enabled = true`), `GitCollector` reads repository `user.name` / `user.email` (plus `GIT_AUTHOR_*` and optional `git_author_emails` / `git_author_names` overrides) and matches `@users.noreply.github.com` addresses so teammates' commits in shared repos are excluded.
- **Cross-platform local storage**: Optional macOS probes degrade cleanly on Linux and Windows. Config and bundle files are written atomically with `0600` permissions; API keys are masked in responses and redacted from logs.
- **Clean-room hygiene gate**: Automated pytest checks ensure zero personal names, emails, company names, internal ticket IDs, or private repository names ship in source files, tests, docs, or `tacit/_web_dist/`.

---

## Development & CI

```bash
# Web UI (Node 22 + pnpm)
cd web && pnpm install --frozen-lockfile && pnpm exec tsc --noEmit && pnpm run test && pnpm run build

# Python (3.12 + uv)
uv pip install -e ".[dev]"
pytest -q
python -X importtime -m tacit.hooks.entry < /dev/null
tacit replay run
```

GitHub Actions (`.github/workflows/ci.yml`) runs both the Web UI and Python verification jobs on every push and pull request to `main`.

## License

MIT
