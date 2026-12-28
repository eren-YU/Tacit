# Tacit v2.1 · Folio Edition

**Local-first Personal Daily Folio Time Machine & Standalone Raw Substrate.**

Tacit quietly ingests your own local engineering traces (AI coding sessions, Git commits filtered strictly to your own author identity, evaluation logs, proof artifacts, and optional manual drop-ins under `~/.tacit/inbox/`), silently removes noise and personal leisure threads, freezes immutable per-day **Tier A / B / C** raw bundles, and compiles them on demand—using your real LLM API key—into an archival **Time Machine × Stripe Press** daily folio deck and deep chronicle pages.

---

## Architecture

1. **Standalone Raw Substrate (`~/.tacit/`)**
   - **Zero Vault Lock-in**: Works out of the box with `obsidian_vaults = []`. Drop extra CSV/JSON/Markdown receipts into `~/.tacit/inbox/YYYY-MM-DD/`.
   - **Tier A (Hard Proofs)**: Own-author Git commits (`git_author_filter_enabled = true`), Harbor/eval results, `*_DONE.json` proof files, and manual inbox drops.
   - **Tier B (Decisions & Intent)**: Filtered AI session decisions, recoveries, and user intent turns across local coding assistants.
   - **Tier C (Open Leads)**: Unfinished threads carried forward into tomorrow's baton.
   - **Silent Hygiene**: Self-repo traces, cron boilerplate, tool-call spam, and leisure threads matching `silent_filter_keywords` are dropped silently before bundling; secrets are redacted and configs are written with `0600` permissions.

2. **Real API-Key Folio Compiler (`tacit compile`)**
   - Strict anti-slop schema validation (`FolioDayV2`), zero offline fake templates posing as AI output.
   - Supports any **OpenAI-compatible** endpoint (DeepSeek, OpenAI, OpenRouter, custom gateways) or **Gemini native** API key stored in `~/.tacit/config.json` (`0600`) or env vars (`TACIT_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `OPENAI_API_KEY`).
   - Cached weekly & STAR **Crystallization** auto-loads instantly when reopening the modal.

3. **Zero-Node Single-Package UI (`tacit serve`)**
   - Prebuilt React/Vite assets are bundled directly inside `tacit/_web_dist/` so `pip install` or `uvx` serves the full interactive Folio cockpit with **no Node.js required**.
   - **Monday–Sunday Natural-Week Alignment**: Fixed 7-day Monday–Sunday week navigation (`← 上一周 / 下一周 → / 本周`) keeps the Folio Stack, Campaign River, and Weekly Crystallization strictly aligned to natural calendar weeks.
   - **Human-in-the-Loop Editing & AI Guided Rewrite**: Edit titles, prose, todos, and tiles inline (automatically locked with `userEdited` protection against batch overwrite), or give a 1-sentence instruction to let the LLM patch missed work from that day's raw bundle.
   - **Read-Only Evidence Drawer & `Cmd+K` History Search**: Click any proof bar to inspect the saved redacted daily bundle (`Tier A / B / C` records), search full history via SQLite FTS5 (`Cmd+K`), browse all distilled **Tacit Laws**, and download `.md` files for any day, natural week, or laws collection in one click.
   - **Full-Screen Settings Page (`⚙ 设置`)**: Configure LLM API keys, project roots & Git author emails, customizable category tracks, automatic free scanning & optional nightly auto-compilation (`tacit nightly`), and privacy keyword filters or date-range data incineration (purging both SQLite and disk bundle/folio files).
   - Ships with a clean-room fictional Open-Source Systems Builder specimen (`样刊示例`) so visitors can explore immediately before connecting a key.

4. **8-Tool Read-Only MCP Server (`tacit mcp`)**
   - `tacit_search_dark_knowledge` — FTS5 search over events, episodes, and proposals
   - `tacit_query_dead_ends` — falsified hypotheses and failure signals
   - `tacit_get_morning_reentry` — current focus & blocker synthesis
   - `tacit_list_project_invariants` — accepted invariants and learned rules
   - `tacit_get_episode_context` — full episode with anchor trace events
   - `tacit_get_latest_folio` — latest or specified `YYYY-MM-DD` `FolioDayV2` chronicle
   - `tacit_list_tacit_laws` — distilled `tacitLaw` rules across compiled folios
   - `tacit_get_tomorrows_baton` — `next_first_cut`, `open_loops`, and per-tile `resume_commands`

---

## Quickstart

```bash
# Install (single package, bundles tacit/_web_dist/)
pip install .
# Or with uv:
uv pip install .

# 1. Scan & freeze local Tier A/B/C substrate bundles (strictly read-only on sources)
tacit substrate --days 7

# 2. Configure your real API key inside ~/.tacit/config.json (0600) or via Web UI ("API 驱动")
#    Then compile your daily folios:
tacit compile --days 7

# 3. Launch the local Folio Web UI (no Node needed)
tacit serve --host 127.0.0.1 --port 7420

# 4. Run read-only MCP stdio server for your coding agent
tacit mcp
```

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
