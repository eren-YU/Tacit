# Tacit v2.4 · Out-of-the-Box Glass-Box Folio Edition

**Local-first Personal Daily Folio Time Machine, Daytime Glass-Box Workbench & Extensible Raw Substrate.**

Tacit quietly ingests your own local engineering traces (AI coding sessions, Git commits filtered strictly to your own author identity, configurable file rules, local JSONL script plugins, HTTP/CLI quick notes, and optional manual drop-ins under `~/.tacit/inbox/`), filters noise into an auditable `filtered.json` drawer, freezes immutable per-day **Tier A / B / C** raw bundles, and compiles them on demand—using your local CLI login, keyless local Ollama/LM Studio, or real LLM API key and chosen editorial style (`press`, `concise`, or `english`)—into an archival **Time Machine × Stripe Press** daily folio deck and deep chronicle pages.

---

## Quickstart

Launch Tacit in one command—**zero clone, zero Node.js, zero config file editing**:

```bash
# 1-line zero-clone launch (starts smart background daemon + opens browser)
uvx --from git+https://github.com/eren-YU/Tacit tacit

# Or install permanently as a local CLI tool:
uv tool install git+https://github.com/eren-YU/Tacit
# (Alternative: pipx install git+https://github.com/eren-YU/Tacit)
```

### Smart Background Daemon (Bare `tacit`)

Running bare `tacit` automatically launches (or reuses) a pure user-space local background server (`~/.tacit/server.json` & `~/.tacit/logs/server.log`, mode `0600`—never touches `launchd` or `systemd`) and opens the Web UI:

```bash
tacit          # Start (or reuse) background daemon and open browser
tacit status   # Show daemon status, URL, PID, and local data stats
tacit stop     # Cleanly stop the background daemon
```

### 30-Second First-Run Welcome Wizard

On first launch, the Web UI opens a **30-Second Welcome Wizard** that automatically probes your local environment:
- **Workspace & Git Identity**: discovers local dev directories (e.g., `~/Projects`, `~/repos`, `~/code`) and pre-fills your own Git name/email for strict multi-author isolation.
- **Detected Tools & One-Click Plugins**: detects Git, Claude Code, Codex, Antigravity, Cursor (auto-installs `cursor_sessions` template), and GitHub CLI `gh` (auto-installs `github_activity` template).
- **Zero-Key LLM Options** (pick what you already have, or skip to use the free Glass-Box Workbench):
  - **Local CLI (zero API key)**: reuse an already logged-in `claude`, `codex`, or `gemini` CLI in read-only mode.
  - **Local Keyless HTTP (zero API key)**: connect directly to local **Ollama** (`http://127.0.0.1:11434/v1`) or **LM Studio** (`http://127.0.0.1:1234/v1`).
  - **API Key Providers**: **Anthropic** (`ANTHROPIC_API_KEY`), **Gemini** (`GEMINI_API_KEY`), **DeepSeek** (`DEEPSEEK_API_KEY`), or any **OpenAI-compatible** endpoint (`OPENAI_API_KEY` / `TACIT_API_KEY`).

Click **一键启用并导入近 7 天工作流** to scan your last 7 days of activity and land directly on today's live Glass-Box Workbench.

### Daily CLI & Local Development Commands

```bash
# 1. Daytime cockpit: inspect yesterday's baton, numbered todos, and today's live events
tacit today

# 2. Quick-log a redacted work note straight into today's live bundle (survives rescans)
tacit log "Finished load test (18ms p99)" -p api -t A

# 3. Mark todo #1 (or an exact todo_id) complete
tacit done 1

# 4. Scan & freeze local Tier A/B/C substrate bundles (strictly read-only on sources)
tacit substrate --days 7

# 5. Compile daily folios using your CLI, local endpoint, or API key
tacit compile --days 7

# 6. Run foreground Web UI (or use bare `tacit` / `tacit start` for daemon mode)
tacit serve --host 127.0.0.1 --port 7420

# 7. Run read-only MCP stdio server for your coding agent
tacit mcp
```

### Open HTTP Ingestion (`POST /api/v2/ingest`)

Push notes, CI markers, or external hook events straight into the live substrate (automatically redacted and preserved across rescans):

```bash
curl -X POST http://127.0.0.1:7420/api/v2/ingest \
  -H "Content-Type: application/json" \
  -d '{"text":"Completed API latency benchmark","project":"api","tier":"A"}'
```

---

## Architecture

1. **Standalone Raw Substrate & Glass-Box Workbench (`~/.tacit/`)**
   - **Zero Vault Lock-in**: Works out of the box with `obsidian_vaults = []`. Drop extra CSV/JSON/Markdown receipts into `~/.tacit/inbox/YYYY-MM-DD/`.
   - **Tier A (Hard Proofs)**: Own-author Git commits (`git_author_filter_enabled = true`), universal `file_rules` matches, plugin emissions, HTTP/CLI notes, and manual inbox drops.
   - **Tier B (Decisions & Intent)**: Filtered AI session decisions, recoveries, and user intent turns across local coding assistants.
   - **Tier C (Open Leads)**: Unfinished threads carried forward into tomorrow's baton.
   - **Auditable Noise Hygiene**: Self-repo traces, cron boilerplate, tool-call spam, and leisure threads matching `silent_filter_keywords` are moved into per-day `filtered.json` with `drop_reason` / `drop_label`. Nothing is silently lost—rescue dropped events, star priority items (`★`), or exclude noise right from the **Daytime Glass-Box Workbench** (`POST /api/v2/substrate/{day}/curate`).
   - **Daytime Glass-Box Workbench & Flip-Card UI**: Uncompiled live days (including today with 0 events) open directly into the Glass-Box Workbench with yesterday's carry-over baton, interactive daily todo checklist, live event timeline, noise audit drawer, `随手记一笔` quick ingest, and a key-free prompt preview modal (`GET /api/v2/folios/{day}/preview`). Compiled days default to the archival Folio card and flip cleanly back to the workbench (`白盒流水台`).

2. **Zero-Key & Real API-Key Folio Compiler (`tacit compile`)**
   - Strict anti-slop schema validation (`FolioDayV2`), zero offline fake templates posing as AI output.
   - Supports **editorial style presets** (`press` Stripe Press Chinese, `concise` crisp engineering Chinese, `english` English chronicle allowing up to 36-char titles) and custom directives via `custom_compile_prompt`.
   - Supports **local CLI logins** (`claude`, `codex`, `gemini` via `provider = "local_cli"`), **keyless local HTTP endpoints** (Ollama / LM Studio on `127.0.0.1` / `localhost` / `::1`), **Anthropic native** (`/v1/messages`), **Gemini native**, and any **OpenAI-compatible** endpoint (DeepSeek, OpenAI, OpenRouter, custom gateways) stored in `~/.tacit/config.json` (`0600`) or env vars (`TACIT_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`).
   - Cached weekly & STAR **Crystallization** auto-loads instantly when reopening the modal.

3. **Zero-Node Single-Package UI (`tacit serve`)**
   - Prebuilt React/Vite assets are bundled directly inside `tacit/_web_dist/` so `pip install` or `uvx` serves the full interactive Folio cockpit with **no Node.js required**.
   - **Monday–Sunday Natural-Week Alignment**: Fixed 7-day Monday–Sunday week navigation keeps the Folio Stack, Campaign River, and Weekly Crystallization aligned to natural calendar weeks.
   - **Human-in-the-Loop Editing & AI Guided Rewrite**: Edit titles, prose, todos, and tiles inline (`userEdited` protection against batch overwrite), or give a 1-sentence instruction to rewrite from that day's raw bundle.
   - **Evidence Drawer, `Cmd+K` Search & Full-Screen Settings (`⚙ 设置`)**: Inspect raw `Tier A / B / C` evidence, search history via SQLite FTS5, browse distilled **Tacit Laws**, configure LLM keys / editorial styles / core collectors / `file_rules` / local plugins, or incinerate date ranges across both SQLite and disk files.
   - Ships with a clean-room fictional Open-Source Systems Builder specimen (`样刊示例`) so visitors can explore immediately before connecting a key.

4. **Universal File Rules (`file_rules`)**
   - Replace hardcoded artifact paths with declarative glob rules in `~/.tacit/config.json` (or the Settings UI): each rule specifies `id`, `label`, `root` (empty = active project roots; non-empty = custom directory), `glob` (e.g., `**/reports/*.json`, `**/benchmark*.json`, `**/result.json`), `tier` (`A` / `B` / `C`), and `enabled`.

5. **Local Script Plugins (`~/.tacit/plugins/`)**
   - Drop executable `*.py` or `*.sh` scripts into `~/.tacit/plugins/` (symlinks, dotfiles, and sensitive paths are ignored; disable any script via `disabled_plugins`).
   - Tacit invokes enabled scripts read-only with `TACIT_SINCE`, `TACIT_UNTIL`, and `TACIT_HOME` environment variables (15s timeout).
   - **JSONL protocol**: print one JSON object per line to `stdout`:
     `{"title": "...", "excerpt": "...", "project": "app", "tier": "A", "kind": "plugin_event", "occurred_at": "ISO-8601", "source_ref": "..."}`
     Plain-text lines fall back safely to redacted Tier B events.
   - Built-in one-click templates (`github_activity`, `cursor_sessions`, `custom_template`) can be installed via `POST /api/v2/plugins/install-template` and tested via `POST /api/v2/plugins/{id}/dry-run` (all credentials redacted).

6. **8-Tool Read-Only MCP Server (`tacit mcp`)**
   - `tacit_search_dark_knowledge` — FTS5 search over events, episodes, and proposals
   - `tacit_query_dead_ends` — falsified hypotheses and failure signals
   - `tacit_get_morning_reentry` — current focus & blocker synthesis
   - `tacit_list_project_invariants` — accepted invariants and learned rules
   - `tacit_get_episode_context` — full episode with anchor trace events
   - `tacit_get_latest_folio` — latest or specified `YYYY-MM-DD` `FolioDayV2` chronicle
   - `tacit_list_tacit_laws` — distilled `tacitLaw` rules across compiled folios
   - `tacit_get_tomorrows_baton` — `next_first_cut`, `open_loops`, and per-tile `resume_commands`

---

## Multi-Author Git Isolation

By default (`git_author_filter_enabled = true`), `GitCollector` reads each repository's `user.email` and `user.name` (plus `GIT_AUTHOR_EMAIL` / `GIT_AUTHOR_NAME` and optional `git_author_emails` / `git_author_names` in `~/.tacit/config.json`), automatically recognizing matching `@users.noreply.github.com` addresses. Commits authored by teammates in shared repos are excluded so your folio only credits your own work.

## Cross-Platform & Privacy

- **macOS, Linux & Windows**: Optional macOS probes (`osascript`, `launchd`) degrade cleanly on Linux and Windows.
- **0600 Secret Hygiene**: `~/.tacit/config.json` and bundle JSONs are written atomically with `0600` permissions; API keys are masked in API responses and redacted from logs.
- **Clean-Room Hygiene Gate**: Automated pytest checks ensure zero personal usernames, private repos, or company names ship inside the repository or compiled `_web_dist/`.

## Development & Tests

```bash
# Rebuild bundled frontend into tacit/_web_dist/
pnpm --dir web run build

# Run full pytest suite (including clean-room privacy & packaging gates)
pytest -q
```

## License

MIT
