"""Typer + Rich command-line interface for Tacit Cognitive Work OS."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading
import webbrowser
from typing import Any

import typer
import uvicorn
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from tacit.api.app import create_app
from tacit.core.config import get_config_path, get_db_path, get_tacit_home, load_config
from tacit.core.db import TacitDB
from tacit.daemon import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    browser_disabled,
    daemon_status,
    probe_health,
    start_daemon,
    stop_daemon,
)

app = typer.Typer(
    name="tacit",
    help="Tacit — Local-first Personal Cognitive Work OS & Tacit Knowledge Refinery.",
    no_args_is_help=False,
    invoke_without_command=True,
    add_completion=False,
)
console = Console()


def _format_daemon_panel(info: dict[str, Any]) -> Panel:
    action = str(info.get("action") or "started")
    status_label = "started" if action == "started" else "already running"
    pid = info.get("pid")
    pid_note = f" (pid {pid})" if pid else ""
    url = str(info.get("url") or f"http://{DEFAULT_HOST}:{DEFAULT_PORT}")
    log_path = str(info.get("log_path") or "")
    body = (
        f"[bold]URL:[/bold] [cyan]{url}[/cyan]\n"
        f"[bold]Status:[/bold] [green]{status_label}[/green]{pid_note}\n"
        f"[bold]Log:[/bold] [dim]{log_path}[/dim]\n\n"
        "[bold]Quick commands:[/bold]\n"
        "  [cyan]tacit today[/cyan]       Show baton, todos, and today's captured events\n"
        "  [cyan]tacit log \"...\"[/cyan]   Record a quick manual work note\n"
        "  [cyan]tacit stop[/cyan]        Stop the background Tacit server"
    )
    return Panel.fit(body, title="Tacit OS", border_style="cyan")


def _schedule_browser_open(host: str, port: int) -> None:
    if browser_disabled():
        return
    display_host = "127.0.0.1" if host in {"0.0.0.0", ""} else host.strip("[]")
    url = f"http://[{display_host}]:{port}" if ":" in display_host else f"http://{display_host}:{port}"

    def _wait_and_open() -> None:
        for _ in range(40):
            if probe_health(host, port, timeout=0.4) is not None:
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
                return
            threading.Event().wait(0.15)

    threading.Thread(target=_wait_and_open, daemon=True).start()


@app.callback(invoke_without_command=True)
def _root_callback(ctx: typer.Context) -> None:
    """Launch the local Tacit daemon and open the workspace when invoked without a subcommand."""
    if ctx.invoked_subcommand is not None:
        return
    try:
        info = start_daemon(open_browser=True)
    except RuntimeError as exc:
        console.print(f"[bold red]Failed to start Tacit daemon:[/bold red]\n{exc}")
        raise typer.Exit(code=1) from exc
    console.print(_format_daemon_panel(info))


def _normalize_refine_output(
    db: TacitDB,
    raw_result: Any,
) -> tuple[Any, list[Any]]:
    if isinstance(raw_result, tuple) and len(raw_result) == 2:
        return raw_result[0], list(raw_result[1])
    if isinstance(raw_result, dict):
        return raw_result.get("run"), list(raw_result.get("proposals", []))
    run_id = getattr(raw_result, "run_id", None)
    if run_id:
        props = [p for p in db.get_proposals(status="all", limit=200) if p.run_id == run_id]
        return raw_result, props
    runs = db.get_runs(limit=1)
    return (runs[0] if runs else None), []


@app.command()
def start(
    host: str = typer.Option(DEFAULT_HOST, help="Bind host address."),
    port: int = typer.Option(DEFAULT_PORT, help="Preferred bind port number."),
    open_browser: bool = typer.Option(False, "--open/--no-open", help="Open the workspace URL in your browser."),
) -> None:
    """Start the detached user-space Tacit daemon (or reuse an existing server)."""
    try:
        info = start_daemon(host=host, port=port, open_browser=open_browser)
    except RuntimeError as exc:
        console.print(f"[bold red]Failed to start Tacit daemon:[/bold red]\n{exc}")
        raise typer.Exit(code=1) from exc
    console.print(_format_daemon_panel(info))


@app.command()
def stop() -> None:
    """Stop the managed user-space Tacit daemon."""
    res = stop_daemon()
    if res.get("stopped"):
        console.print(f"[bold green]Stopped[/bold green] Tacit daemon (pid {res.get('pid')}).")
    else:
        console.print("[dim]Tacit daemon is not running (any stale state was cleaned).[/dim]")


@app.command()
def serve(
    host: str = typer.Option(DEFAULT_HOST, help="Bind host address."),
    port: int = typer.Option(DEFAULT_PORT, help="Bind port number."),
    open_browser: bool = typer.Option(False, "--open/--no-open", help="Open the workspace URL in your browser."),
) -> None:
    """Start the local Tacit FastAPI server and web workspace in the foreground."""
    console.print(
        Panel.fit(
            f"[bold]Tacit OS[/bold] listening on [cyan]http://{host}:{port}[/cyan]\n"
            f"[dim]Home: {get_tacit_home()}[/dim]",
            border_style="cyan",
        )
    )
    if open_browser:
        _schedule_browser_open(host, port)
    uvicorn.run(create_app(), host=host, port=port, log_level="info")


@app.command(hidden=True)
def scan(
    days: int = typer.Option(7, min=1, max=90, help="Lookback window in days."),
    rescan: bool = typer.Option(False, "--rescan", help="Ignore collector cursors and rescan."),
) -> None:
    """Ingest local read-only work traces and rebuild intent episodes and causal atlas."""
    from tacit.collectors.orchestrator import CollectorOrchestrator

    cfg = load_config()
    db = TacitDB()
    orchestrator = CollectorOrchestrator(db, cfg)

    with console.status(f"[cyan]Scanning last {days} day(s)...[/cyan]"):
        result = orchestrator.run_scan(days=days, rescan=rescan, rebuild_graph=True)

    summary_table = Table(
        title=f"Tacit Scan Summary ({result.window_start[:10]} → {result.window_end[:10]})",
        box=box.ROUNDED,
    )
    summary_table.add_column("Source", style="bold")
    summary_table.add_column("State")
    summary_table.add_column("Events", justify="right")
    summary_table.add_column("Time (s)", justify="right")
    summary_table.add_column("Notes", overflow="fold")

    for col in result.collectors:
        state_style = "green" if col.state in {"ok", "completed", "ready"} else "yellow"
        if col.errors:
            state_style = "red"
        note = "; ".join(col.errors[:2]) if col.errors else col.limits
        summary_table.add_row(
            col.source,
            f"[{state_style}]{col.state}[/{state_style}]",
            str(col.events_found),
            f"{col.elapsed_seconds:.2f}",
            note or "—",
        )

    console.print(summary_table)
    console.print(
        f"[bold green]Done[/bold green] in {result.elapsed_seconds:.2f}s · "
        f"ingested [bold]{result.total_events_ingested}[/bold] "
        f"([cyan]+{result.new_events} new[/cyan]) · "
        f"episodes [bold]{result.episodes_built}[/bold] · "
        f"threads [bold]{result.threads_built}[/bold]"
    )


@app.command(hidden=True)
def refine(
    days: int = typer.Option(7, min=1, max=90, help="Lookback window in days."),
    pack: str = typer.Option("ai-native-builder", help="Council pack ID."),
    threshold: float = typer.Option(8.8, min=5.0, max=10.0, help="Red-team pass threshold."),
) -> None:
    """Run the adversarial council pipeline over recent cognitive traces."""
    from tacit.council.pipeline import CouncilPipeline

    cfg = load_config()
    db = TacitDB()
    pipeline = CouncilPipeline(db, cfg)

    with console.status(
        f"[cyan]Running council pack '{pack}' (threshold {threshold:.1f}) over {days} day(s)...[/cyan]"
    ):
        raw_result = asyncio.run(
            pipeline.run(days=days, pack_id=pack, threshold=threshold, progress_cb=None)
        )

    summary, proposals = _normalize_refine_output(db, raw_result)

    table = Table(
        title=f"Council Refine Results — {pack} (threshold {threshold:.1f})",
        box=box.ROUNDED,
    )
    table.add_column("Verdict", style="bold")
    table.add_column("Type")
    table.add_column("Score", justify="right")
    table.add_column("Title", overflow="fold")
    table.add_column("Project")

    for prop in proposals:
        passed = prop.status != "intercepted"
        verdict = "[green]PASSED[/green]" if passed else "[red]INTERCEPTED[/red]"
        table.add_row(
            verdict,
            prop.proposal_type,
            f"{prop.red_team_score:.1f}",
            prop.title,
            prop.project or "—",
        )

    console.print(table)
    if summary is not None:
        console.print(
            f"[bold]Run {summary.run_id}[/bold] · "
            f"passed [green]{summary.proposals_passed}[/green] · "
            f"intercepted [red]{summary.proposals_intercepted}[/red] · "
            f"tokens [dim]{summary.total_tokens:,}[/dim] · "
            f"compression [cyan]{summary.compression_ratio or '—'}[/cyan]"
        )


@app.command()
def status() -> None:
    """Show local database counts, latest council run, and configuration paths."""
    cfg = load_config()
    db = TacitDB()
    counts = db.count_proposals_by_status()
    runs = db.get_runs(limit=1)
    latest_run = runs[0] if runs else None

    table = Table(title="Tacit OS Status", box=box.ROUNDED, show_header=False)
    table.add_column("Key", style="bold cyan")
    table.add_column("Value")

    ds = daemon_status()
    if ds["running"]:
        mode = f"managed pid={ds['pid']}" if ds["managed"] else "unmanaged"
        daemon_label = f"[green]running[/green] · {ds['url']} ({mode})"
    else:
        daemon_label = f"[dim]stopped[/dim] · {ds['url']}"

    table.add_row("TACIT_HOME", str(get_tacit_home()))
    table.add_row("Daemon", daemon_label)
    table.add_row("Config Path", str(get_config_path()))
    table.add_row("Database Path", str(get_db_path()))
    table.add_row("Active Pack", cfg.active_pack_id)
    table.add_row("Red-Team Threshold", f"{cfg.red_team_threshold:.1f}")
    table.add_row("Gateway Mode", f"{cfg.gateway.provider} (key={'yes' if cfg.gateway.api_key else 'no'})")
    table.add_row("Collection Paused", "yes" if cfg.collection_paused else "no")
    table.add_row("Events", f"{db.count_events():,}")
    table.add_row("Episodes", f"{len(db.get_episodes(limit=10000)):,}")
    table.add_row("Threads", f"{len(db.get_threads()):,}")
    table.add_row(
        "Proposals",
        f"inbox={counts['inbox']} · accepted={counts['accepted']} · "
        f"dismissed={counts['dismissed']} · intercepted={counts['intercepted']}",
    )
    table.add_row("Taste Rules", str(len(db.get_taste_rules(active_only=False))))
    table.add_row("Council Runs", str(len(db.get_runs(limit=1000))))
    if latest_run:
        table.add_row(
            "Latest Run",
            f"{latest_run.run_id} ({latest_run.status}) · {latest_run.started_at} · "
            f"passed={latest_run.proposals_passed}, intercepted={latest_run.proposals_intercepted}",
        )
    else:
        table.add_row("Latest Run", "none yet")

    console.print(table)


@app.command(hidden=True)
def packs() -> None:
    """List built-in and custom council packs."""
    from tacit.council.packs import list_packs

    cfg = load_config()
    available = list_packs()
    table = Table(title="Council Packs", box=box.ROUNDED)
    table.add_column("ID", style="bold")
    table.add_column("Name")
    table.add_column("Threshold", justify="right")
    table.add_column("Seats", justify="right")
    table.add_column("Source")
    table.add_column("Tagline", overflow="fold")

    for p in available:
        active_mark = " [green](active)[/green]" if p.pack_id == cfg.active_pack_id else ""
        table.add_row(
            f"{p.pack_id}{active_mark}",
            p.name,
            f"{p.default_threshold:.1f}",
            str(len(p.seats)),
            "builtin" if p.builtin else "custom",
            p.tagline,
        )

    console.print(table)


@app.command()
def mcp(
    db_path: str | None = typer.Option(None, "--db", help="Optional custom SQLite DB path."),
) -> None:
    """Start Tacit's read-only MCP JSON-RPC 2.0 stdio server for AI coding agents."""
    from tacit.mcp.server import run_stdio_server

    run_stdio_server(db_path=db_path)


@app.command()
def substrate(
    days: int = typer.Option(7, min=1, max=30, help="Lookback window in days."),
    rescan: bool = typer.Option(False, "--rescan", help="Ignore collector cursors and rebuild raw bundles."),
) -> None:
    """Build standalone ~/.tacit/bundles/YYYY-MM-DD/ snapshots with silent noise filtering."""
    from tacit.substrate.bundler import SubstrateBundler

    cfg = load_config()
    db = TacitDB()
    bundler = SubstrateBundler(db=db, config=cfg)

    with console.status(f"[cyan]Building standalone raw bundles for last {days} day(s)...[/cyan]"):
        result = bundler.build_bundles(days=days, rescan=rescan)

    fs = result["filtered_stats"]
    table = Table(
        title=f"Tacit Raw Substrate ({len(result['active_roots'])} active roots, +{len(result['auto_discovered_roots'])} auto-discovered)",
        box=box.ROUNDED,
    )
    table.add_column("Day", style="bold")
    table.add_column("Tier A (Proofs)", justify="right")
    table.add_column("Tier B (Decisions)", justify="right")
    table.add_column("Tier C (Open)", justify="right")
    table.add_column("Projects", overflow="fold")
    for m in result["manifests"]:
        table.add_row(
            str(m["day"]),
            str(m["tier_a_count"]),
            str(m["tier_b_count"]),
            str(m["tier_c_count"]),
            ", ".join(m["projects"][:4]) or "—",
        )
    console.print(table)
    console.print(
        f"[bold green]Done[/bold green] in {result['elapsed_seconds']:.2f}s · "
        f"raw [bold]{result['raw_events']}[/bold] → clean [bold]{result['clean_events']}[/bold] "
        f"(silently filtered: self/cron={fs['self_or_cron']}, personal={fs['non_work_personal']}, noise={fs['ephemeral_noise']})"
    )


@app.command()
def compile(
    days: int = typer.Option(8, min=1, max=30, help="Number of recent days to compile."),
    day: str = typer.Option("", help="Compile only a specific YYYY-MM-DD day."),
    force: bool = typer.Option(False, "--force", help="Ignore bundle SHA cache and recompile."),
) -> None:
    """Compile frozen raw bundles into FolioDayV2 entries using a real runtime LLM API Key."""
    from tacit.folio.compiler import FolioLLMCompiler
    from tacit.folio.schema import ApiKeyRequiredError

    cfg = load_config()
    db = TacitDB()
    compiler = FolioLLMCompiler(db=db, config=cfg)
    try:
        if day.strip():
            folios = [asyncio.run(compiler.compile_day(day.strip(), force=force))]
        else:
            folios = asyncio.run(compiler.compile_days(days=days, force=force))
    except ApiKeyRequiredError as exc:
        console.print(f"[bold red]API Key Required:[/bold red] {exc}")
        raise typer.Exit(code=2) from exc

    table = Table(title="Tacit v2.1 Compiled Folios", box=box.ROUNDED)
    table.add_column("Day", style="bold")
    table.add_column("Headline", overflow="fold")
    table.add_column("Tiles", justify="right")
    table.add_column("Model")
    for f in folios:
        table.add_row(f.id, f.headline, str(len(f.tiles)), f.compiledModel)
    console.print(table)


@app.command()
def nightly(
    days: int = typer.Option(2, min=1, max=30, help="Lookback window in days."),
) -> None:
    """Run nightly standalone substrate scan and (if API key configured) compile non-edited folios."""
    from tacit.core.config import resolve_runtime_api_key
    from tacit.folio.compiler import FolioLLMCompiler
    from tacit.substrate.bundler import SubstrateBundler

    cfg = load_config()
    if cfg.collection_paused:
        console.print("[yellow]Collection is paused; skipping nightly run.[/yellow]")
        return

    db = TacitDB()
    bundler = SubstrateBundler(db=db, config=cfg)
    result = bundler.build_bundles(days=days, rescan=False)
    console.print(
        f"[green]Nightly substrate scan complete:[/green] "
        f"{result['bundles_built']} bundle(s), {result['clean_events']} clean event(s)."
    )

    api_key, key_src = resolve_runtime_api_key(cfg)
    if not api_key:
        console.print("[dim]No runtime API key configured; skipped LLM Folio compilation.[/dim]")
        return

    compiler = FolioLLMCompiler(db=db, config=cfg)
    folios = asyncio.run(compiler.compile_days(days=days, force=False))
    console.print(
        f"[bold green]Nightly Folio compilation complete[/bold green] ({key_src}): "
        f"{len(folios)} day(s) ready."
    )


@app.command()
def doctor() -> None:
    """Run read-only environment & integration diagnostics without mutating host files."""
    from tacit.scheduler.launchd import diagnose_environment

    db = TacitDB()
    cfg = load_config()
    report = diagnose_environment(db=db, config=cfg)
    table = Table(title="Tacit Environment Doctor", box=box.ROUNDED)
    table.add_column("Check", style="bold")
    table.add_column("Status")
    table.add_column("Detail", overflow="fold")
    for item in report.get("checks", []):
        st = str(item.get("status", "unknown"))
        color = "green" if st == "ok" else ("yellow" if st == "warn" else "red")
        table.add_row(str(item.get("name", "")), f"[{color}]{st}[/{color}]", str(item.get("detail", "")))
    console.print(table)
    console.print(f"[bold]Summary:[/bold] {report.get('summary', '')}")


def _cli_today_str(cfg: Any) -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from tacit.security.guardrails import TZ

    try:
        tz = ZoneInfo(cfg.timezone)
    except Exception:
        tz = TZ
    return datetime.now(tz).strftime("%Y-%m-%d")


@app.command()
def today(
    rescan: bool = typer.Option(False, "--rescan", help="Force a 2-day substrate scan before displaying today."),
) -> None:
    """Show yesterday's baton, today's todo checklist, and live captured events."""
    import json

    from tacit.core.config import get_bundles_dir
    from tacit.substrate.bundler import SubstrateBundler

    cfg = load_config()
    db = TacitDB()
    today_day = _cli_today_str(cfg)
    bundle_dir = get_bundles_dir() / today_day

    if rescan or not (bundle_dir / "manifest.json").exists():
        bundler = SubstrateBundler(db=db, config=cfg)
        with console.status(f"[cyan]Scanning recent activity for {today_day}...[/cyan]"):
            bundler.build_bundles(days=2, rescan=rescan)

    todo_payload = db.list_todos_for_day(today_day, include_carryover=True)
    baton = str(todo_payload.get("baton") or "").strip()
    baton_from = str(todo_payload.get("baton_from_day") or "").strip()
    todos = list(todo_payload.get("todos") or [])

    if baton:
        baton_title = f"Baton from {baton_from}" if baton_from else "Yesterday's Baton"
        console.print(Panel(baton, title=baton_title, border_style="yellow"))
    else:
        console.print(Panel("No prior folio baton yet. Start logging with `tacit log \"...\"`.", title="Baton", border_style="dim"))

    if todos:
        lines: list[str] = []
        for idx, item in enumerate(todos, 1):
            mark = "✓" if item.get("done") else " "
            proj = f" [dim]({item['project']})[/dim]" if item.get("project") else ""
            lines.append(f"{idx}. [{mark}] {item.get('text', '')}{proj}")
        todo_body = "\n".join(lines)
    else:
        todo_body = "[dim]No todos for today yet.[/dim]"
    console.print(Panel(todo_body, title=f"Todos — {today_day}", border_style="cyan"))

    def _read_list(name: str) -> list[dict[str, Any]]:
        path = bundle_dir / name
        if not path.exists():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, list) else []
        except Exception:
            return []

    proofs = [x for x in _read_list("proofs.json") if x.get("curation") != "exclude"]
    decisions = [x for x in _read_list("decisions.json") if x.get("curation") != "exclude"]
    open_leads = [x for x in _read_list("open_leads.json") if x.get("curation") != "exclude"]

    ev_rows = [
        *[(("A", r)) for r in proofs],
        *[(("B", r)) for r in decisions],
        *[(("C", r)) for r in open_leads],
    ]
    ev_rows.sort(key=lambda pair: str(pair[1].get("occurred_at") or ""), reverse=True)

    if ev_rows:
        ev_lines: list[str] = []
        for tier, row in ev_rows[:12]:
            occ = str(row.get("occurred_at") or "")
            hhmm = occ[11:16] if len(occ) >= 16 else "--:--"
            star = "★ " if row.get("curation") == "star" else ""
            src = str(row.get("source") or "")
            proj = str(row.get("project") or "general")
            title = str(row.get("title") or row.get("excerpt") or "").strip()[:90]
            ev_lines.append(f"[bold]{tier}[/bold] {hhmm} [{src}] [cyan]{proj}[/cyan] · {star}{title}")
        ev_body = "\n".join(ev_lines)
        if len(ev_rows) > 12:
            ev_body += f"\n[dim]... and {len(ev_rows) - 12} more event(s)[/dim]"
    else:
        ev_body = "[dim]No events captured today yet.[/dim]"
    console.print(
        Panel(
            ev_body,
            title=f"Today's Events ({today_day} · A={len(proofs)} B={len(decisions)} C={len(open_leads)})",
            border_style="green",
        )
    )


@app.command()
def done(
    target: str = typer.Argument(..., help="1-based todo index from `tacit today` or exact todo_id."),
) -> None:
    """Mark a todo item as done by its 1-based number or exact todo_id."""
    cfg = load_config()
    db = TacitDB()
    today_day = _cli_today_str(cfg)
    raw = target.strip()
    clean_num = raw.lstrip("#")
    todo_id = raw

    if clean_num.isdigit():
        idx = int(clean_num)
        payload = db.list_todos_for_day(today_day, include_carryover=True)
        todos = list(payload.get("todos") or [])
        if idx < 1 or idx > len(todos):
            console.print(f"[bold red]Error:[/bold red] Todo #{idx} not found (total {len(todos)} for {today_day}).")
            raise typer.Exit(code=1)
        todo_id = str(todos[idx - 1].get("todo_id") or "")

    updated = db.toggle_daily_todo(todo_id, done=True)
    if updated is None:
        console.print(f"[bold red]Error:[/bold red] Todo not found: {raw}")
        raise typer.Exit(code=1)
    console.print(f"[bold green]✓ Done:[/bold green] {updated.get('text', '')} [dim]({updated.get('todo_id', '')})[/dim]")


@app.command()
def log(
    text: str = typer.Argument(..., help="Quick work note to record into today's live substrate."),
    project: str = typer.Option("general", "-p", "--project", help="Project tag."),
    tier: str = typer.Option("B", "-t", "--tier", help="Evidence tier: A, B, or C."),
) -> None:
    """Record a redacted manual work note and refresh today's substrate bundle."""
    from datetime import datetime
    from uuid import uuid4
    from zoneinfo import ZoneInfo

    from tacit.core.schemas import TraceEvent
    from tacit.security.guardrails import TZ, iso, make_event_id, redact
    from tacit.substrate.bundler import SubstrateBundler

    clean_raw = (text or "").strip()
    if not clean_raw:
        console.print("[bold red]Error:[/bold red] Log text must not be empty.")
        raise typer.Exit(code=1)
    clean_tier = (tier or "B").strip().upper()
    if clean_tier not in {"A", "B", "C"}:
        console.print(f"[bold red]Error:[/bold red] Invalid tier '{tier}'. Choose A, B, or C.")
        raise typer.Exit(code=1)

    cfg = load_config()
    try:
        tz = ZoneInfo(cfg.timezone)
    except Exception:
        tz = TZ
    now_dt = datetime.now(tz)
    ev_day = now_dt.strftime("%Y-%m-%d")
    occ_iso = iso(now_dt)
    clean_text = redact(clean_raw)[:4000]
    clean_title = redact(clean_text.splitlines()[0][:80])[:160]
    clean_project = (project or "general").strip() or "general"
    event_id = make_event_id("ingest", f"{occ_iso}:{uuid4().hex[:8]}", "user_note", clean_text)

    ev = TraceEvent(
        event_id=event_id,
        source="ingest",
        kind="user_note",
        occurred_at=occ_iso,
        day=ev_day,
        thread_id=f"ingest:{ev_day}",
        project=clean_project,
        cwd="",
        title=clean_title,
        role="user",
        excerpt=clean_text,
        source_ref="cli:log",
        time_basis="event_timestamp",
        is_error=False,
        truncated=len(clean_raw) > 4000,
        metadata={"tier": clean_tier, "manual_ingest": True},
    )
    db = TacitDB()
    db.upsert_events([ev])
    bundler = SubstrateBundler(db=db, config=cfg)
    bundler.refresh_single_day_bundle(ev_day)
    console.print(
        f"[bold green]Logged[/bold green] [cyan]{ev_day}[/cyan] · "
        f"Tier [bold]{clean_tier}[/bold] · project=[cyan]{clean_project}[/cyan] · {clean_title}"
    )


folio_app = typer.Typer(
    name="folio",
    help="Inspect and restore immutable folio revision history.",
    add_completion=False,
)
replay_app = typer.Typer(
    name="replay",
    help="Run deterministic replay suites and capture day bundles.",
    add_completion=False,
)
hooks_app = typer.Typer(
    name="hooks",
    help="Install, inspect, diagnose, and preview agent memory hooks.",
    add_completion=False,
)
app.add_typer(folio_app, name="folio")
app.add_typer(replay_app, name="replay")
app.add_typer(hooks_app, name="hooks")


def _load_day_digests(db: TacitDB | None, days: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    roots: dict[str, str] = {}
    folios: dict[str, str] = {}
    if db is None or not days:
        return roots, folios
    try:
        with db._lock, db._conn() as conn:
            for d in days:
                b_row = conn.execute(
                    """
                    SELECT rev_id FROM bundle_revisions
                    WHERE day = ?
                    ORDER BY created_at DESC, rowid DESC
                    LIMIT 1
                    """,
                    (d,),
                ).fetchone()
                if b_row is not None and b_row["rev_id"]:
                    roots[d] = str(b_row["rev_id"])
                f_row = conn.execute(
                    "SELECT head_rev FROM folios_v2 WHERE day = ?",
                    (d,),
                ).fetchone()
                if f_row is not None and f_row["head_rev"]:
                    folios[d] = str(f_row["head_rev"])
    except Exception:
        return {}, {}
    return roots, folios


def _print_verify_report(
    db: TacitDB | None,
    report: dict[str, Any],
    *,
    title: str = "Tacit Ledger Verification",
) -> None:
    day_items = list(report.get("days") or [])
    day_names = [str(item.get("day") or "") for item in day_items if item.get("day")]
    roots_by_day, folios_by_day = _load_day_digests(db, day_names)

    root_err_codes = {
        "day_root_mismatch",
        "manifest_root_mismatch",
        "chain_root_mismatch",
        "bundle_missing",
        "object_corrupt_or_missing",
    }

    table = Table(title=title, box=box.ROUNDED)
    table.add_column("Day", style="bold")
    table.add_column("State")
    table.add_column("Root")
    table.add_column("Folio")
    table.add_column("Evidence")
    table.add_column("Status")
    table.add_column("Errors", overflow="fold")

    for item in day_items:
        d = str(item.get("day") or "")
        state = str(item.get("state") or "untracked")
        is_purged = bool(item.get("purged"))
        day_errs = list(item.get("errors") or [])
        day_warns = list(item.get("warnings") or [])
        err_codes = {str(e.get("code") or "") for e in day_errs}
        warn_codes = {str(w.get("code") or "") for w in day_warns}

        raw_root = roots_by_day.get(d, "")
        if is_purged:
            root_cell = "[dim]purged[/dim]"
        elif not raw_root:
            root_cell = "[dim]—[/dim]"
        else:
            root_short = raw_root[:12]
            if err_codes & root_err_codes:
                root_cell = f"[red]{root_short}[/red]"
            elif "legacy_unsealed_root" in warn_codes:
                root_cell = f"[yellow]{root_short}[/yellow]"
            else:
                root_cell = root_short

        raw_folio = folios_by_day.get(d, "")
        if is_purged or not raw_folio:
            folio_cell = "[dim]—[/dim]"
        else:
            folio_short = raw_folio[:12]
            if any(c.startswith("folio_") for c in err_codes):
                folio_cell = f"[red]{folio_short}[/red]"
            elif "legacy_folio_rev" in warn_codes:
                folio_cell = f"[yellow]{folio_short}[/yellow]"
            else:
                folio_cell = folio_short

        ev_errs = sum(1 for e in day_errs if str(e.get("code") or "") == "unresolved_evidence_id")
        if ev_errs > 0:
            evidence_cell = f"[red]fail ({ev_errs})[/red]"
        elif is_purged or not raw_folio:
            evidence_cell = "[dim]—[/dim]"
        else:
            evidence_cell = "[green]ok[/green]"

        if not item.get("ok"):
            status_cell = "[red]fail[/red]"
        elif is_purged:
            status_cell = "[dim]purged[/dim]"
        elif day_warns:
            status_cell = "[yellow]warn[/yellow]"
        else:
            status_cell = "[green]ok[/green]"

        if day_errs:
            detail_cell = "; ".join(str(e.get("message") or e.get("code") or "") for e in day_errs)
        elif day_warns:
            detail_cell = "; ".join(f"warn: {w.get('message') or w.get('code') or ''}" for w in day_warns)
        else:
            detail_cell = "—"

        table.add_row(d, state, root_cell, folio_cell, evidence_cell, status_cell, detail_cell)

    if day_items:
        console.print(table)
    else:
        console.print("[dim]No days to verify.[/dim]")

    all_errors = list(report.get("errors") or [])
    all_warnings = list(report.get("warnings") or [])
    for err in all_errors:
        if err.get("scope"):
            console.print(
                f"[bold red]{err.get('scope')}[/bold red] ({err.get('code', 'error')}): "
                f"{err.get('message', '')}"
            )
    for warn in all_warnings:
        if warn.get("scope"):
            console.print(
                f"[bold yellow]{warn.get('scope')}[/bold yellow] ({warn.get('code', 'warning')}): "
                f"{warn.get('message', '')}"
            )

    overall = "[bold green]OK[/bold green]" if report.get("ok") else "[bold red]FAILED[/bold red]"
    console.print(
        f"Verification {overall} · checked [bold]{report.get('checked_days', 0)}[/bold] day(s) · "
        f"errors [bold]{len(all_errors)}[/bold] · warnings [bold]{len(all_warnings)}[/bold]"
    )


@app.command()
def verify(
    day: str = typer.Option("", "--day", help="Verify only a specific YYYY-MM-DD day."),
    verify_all: bool = typer.Option(False, "--all", help="Verify all recorded days."),
    deep: bool = typer.Option(False, "--deep", help="Re-hash content-addressed objects in the store."),
) -> None:
    """Verify hash-chain integrity, day roots, folio HEADs, evidence IDs, signatures, and OTS proofs."""
    from tacit.ledger.verify import verify_ledger

    cfg = load_config()
    db = TacitDB()
    report = verify_ledger(
        db,
        day=day.strip() or None,
        verify_all=verify_all,
        deep=deep,
        cfg=cfg.ledger,
    )
    _print_verify_report(db, report)
    if not report.get("ok"):
        raise typer.Exit(code=1)


@app.command()
def seal(
    day: str = typer.Option("", "--day", help="Seal or amend only a specific YYYY-MM-DD day."),
    reseal: bool = typer.Option(False, "--reseal", help="Amend already-sealed day(s) with a new revision."),
) -> None:
    """Seal eligible days into the verifiable ledger (or amend sealed days with --reseal)."""
    from tacit.ledger.seal import seal_due_days

    cfg = load_config()
    db = TacitDB()
    try:
        results = seal_due_days(
            db,
            cfg=cfg.ledger,
            target_day=day.strip() or None,
            reseal=reseal,
        )
    except ValueError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    if not results:
        console.print("[dim]No days needed sealing or amending.[/dim]")
        return

    table = Table(title="Tacit Ledger Seal", box=box.ROUNDED)
    table.add_column("Day", style="bold")
    table.add_column("Op")
    table.add_column("State")
    table.add_column("Root")
    table.add_column("Counts (A/B/C/filt)", justify="right")
    table.add_column("Seq", justify="right")

    for rec in results:
        counts = rec.get("counts") or {}
        counts_str = (
            f"{counts.get('A', 0)}/{counts.get('B', 0)}/"
            f"{counts.get('C', 0)}/{counts.get('filtered', 0)}"
        )
        entry = rec.get("ledger_entry")
        seq_str = str(entry.get("seq")) if isinstance(entry, dict) and entry.get("seq") is not None else "—"
        table.add_row(
            str(rec.get("day") or ""),
            str(rec.get("op") or ""),
            str(rec.get("state") or ""),
            str(rec.get("rev_id") or "")[:12],
            counts_str,
            seq_str,
        )

    console.print(table)
    console.print(f"[bold green]Done:[/bold green] {len(results)} day(s) processed.")


@app.command()
def backup(
    out: str = typer.Option(..., "--out", help="Destination path for the backup .tar.gz archive."),
) -> None:
    """Create a consistent snapshot backup archive of the Tacit home directory."""
    from tacit.ledger.backup import create_backup

    try:
        res = create_backup(Path(out))
    except (OSError, ValueError) as exc:
        console.print(f"[bold red]Backup failed:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    items = ", ".join(str(x) for x in (res.get("items") or [])) or "none"
    console.print(
        f"[bold green]Backup created:[/bold green] {res.get('path')} · "
        f"{int(res.get('size_bytes') or 0):,} bytes · items=[cyan]{items}[/cyan]"
    )


@app.command()
def restore(
    archive: str = typer.Argument(..., help="Path to a Tacit backup .tar.gz archive."),
) -> None:
    """Safely restore a Tacit backup archive and verify the restored ledger."""
    import tarfile

    from tacit.ledger.backup import restore_backup

    try:
        res = restore_backup(Path(archive))
    except (FileNotFoundError, ValueError, OSError, tarfile.TarError) as exc:
        console.print(f"[bold red]Restore failed:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    restored_home = Path(str(res.get("tacit_home") or get_tacit_home()))
    db_path = restored_home / "tacit.db"
    db = TacitDB(db_path) if db_path.is_file() else None
    verify_res = res.get("verify") if isinstance(res.get("verify"), dict) else {"ok": False, "errors": []}

    console.print(
        f"Restored [bold]{int(res.get('files_restored') or 0)}[/bold] file(s) into "
        f"[cyan]{restored_home}[/cyan]."
    )
    _print_verify_report(db, verify_res, title="Restored Ledger Verification")
    if not res.get("ok"):
        raise typer.Exit(code=1)


@folio_app.command("history")
def folio_history(
    day: str = typer.Argument(..., help="Day (YYYY-MM-DD) whose folio revisions to list."),
) -> None:
    """Print recorded immutable folio revisions for a day."""
    from tacit.ledger.seal import get_folio_revisions

    db = TacitDB()
    revs = get_folio_revisions(db, day)
    if not revs:
        console.print(f"[dim]No folio revisions found for {day}.[/dim]")
        return

    table = Table(title=f"Folio Revision History — {day}", box=box.ROUNDED)
    table.add_column("Rev", style="bold")
    table.add_column("Op")
    table.add_column("Author")
    table.add_column("Coverage", justify="right")
    table.add_column("Created At")

    for r in revs:
        rev_short = str(r.get("rev_id") or "")[:12]
        if r.get("is_head"):
            rev_cell = f"[green]{rev_short}[/green] [dim](HEAD)[/dim]"
        else:
            rev_cell = rev_short
        author_kind = str(r.get("author_kind") or "")
        author_detail = str(r.get("author_detail") or "")
        author_cell = f"{author_kind}:{author_detail}" if author_detail else (author_kind or "—")
        ev = r.get("evidence") if isinstance(r.get("evidence"), dict) else {}
        cov = ev.get("coverage")
        cov_cell = f"{float(cov):.2f}" if isinstance(cov, (int, float)) and not isinstance(cov, bool) else "—"
        table.add_row(rev_cell, str(r.get("op") or ""), author_cell, cov_cell, str(r.get("created_at") or ""))

    console.print(table)


@folio_app.command("restore")
def folio_restore(
    day: str = typer.Argument(..., help="Day (YYYY-MM-DD) to restore."),
    rev: str = typer.Argument(..., help="Target revision ID (full SHA-256 or unique prefix)."),
) -> None:
    """Restore a historical folio revision as the new HEAD."""
    from tacit.ledger.seal import get_folio_revisions, restore_folio_revision

    cfg = load_config()
    db = TacitDB()
    target_rev = rev.strip().lower()
    if len(target_rev) < 64:
        matches = [
            str(r.get("rev_id") or "")
            for r in get_folio_revisions(db, day)
            if str(r.get("rev_id") or "").lower().startswith(target_rev)
        ]
        if len(matches) == 1:
            target_rev = matches[0]
        elif len(matches) > 1:
            console.print(
                f"[bold red]Error:[/bold red] Ambiguous revision prefix '{rev}' matched {len(matches)} revisions."
            )
            raise typer.Exit(code=1)

    try:
        res = restore_folio_revision(db, day, target_rev, cfg=cfg.ledger)
    except ValueError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[bold green]Restored[/bold green] [cyan]{res.get('day')}[/cyan] · "
        f"from [dim]{str(res.get('restored_from') or '')[:12]}[/dim] → "
        f"HEAD [bold]{str(res.get('rev_id') or '')[:12]}[/bold]"
    )


@replay_app.command("run")
def replay_run(
    live: bool = typer.Option(False, "--live", help="Invoke the configured live LLM instead of cassettes."),
    record: bool = typer.Option(False, "--record", help="Record live LLM responses into cassettes."),
    case: str = typer.Option("", "--case", help="Filter replay cases by name substring."),
) -> None:
    """Run the deterministic replay regression suite and print a score table."""
    from tacit.replay.runner import run_replay_suite

    mode = "live" if live else "recorded"
    if record and not live:
        console.print("[yellow]Note:[/yellow] --record only writes cassettes when --live is enabled.")

    report = run_replay_suite(mode=mode, record=record, case_filter=case)

    table = Table(title=f"Tacit Replay Suite ({report.mode})", box=box.ROUNDED)
    table.add_column("Case", style="bold")
    table.add_column("Status")
    table.add_column("Schema", justify="center")
    table.add_column("Coverage", justify="right")
    table.add_column("Invalid", justify="right")
    table.add_column("Slop", justify="right")
    table.add_column("Mentions", justify="right")
    table.add_column("Notes", overflow="fold")

    for res in report.results:
        if res.status == "pass":
            st_cell = "[green]pass[/green]"
        elif res.status == "miss":
            st_cell = "[yellow]miss[/yellow]"
        else:
            st_cell = f"[red]{res.status}[/red]"
        schema_cell = "[green]ok[/green]" if res.schema_ok else "[red]fail[/red]"
        slop_count = len(res.slop_terms) + len(res.banned_terms)
        notes = res.message if res.status != "pass" else (f"recorded: {Path(res.recorded_to).name}" if res.recorded_to else "ok")
        table.add_row(
            res.case,
            st_cell,
            schema_cell,
            f"{res.coverage:.2f}",
            str(res.invalid_evidence),
            str(slop_count),
            f"{res.must_mention_hit_rate:.2f}",
            notes,
        )

    console.print(table)
    for reg in report.regressions:
        console.print(f"[bold red]Regression:[/bold red] {reg}")

    overall = "[bold green]PASS[/bold green]" if report.ok else "[bold red]FAIL[/bold red]"
    console.print(
        f"Replay {overall} · total={report.total} passed=[green]{report.passed}[/green] "
        f"failed=[red]{report.failed}[/red] missed=[yellow]{report.missed}[/yellow] "
        f"errors=[red]{report.errors}[/red] avg_coverage={report.avg_coverage:.2f}"
    )
    if not report.ok:
        raise typer.Exit(code=1)


@replay_app.command("capture")
def replay_capture(
    day: str = typer.Option(..., "--day", help="Day (YYYY-MM-DD) to capture from local bundles."),
    name: str = typer.Option("", "--name", help="Optional replay case directory name."),
) -> None:
    """Capture a day bundle into ~/.tacit/replay/ as a private replay case."""
    from tacit.replay.capture import capture_day_case

    try:
        case_dir = capture_day_case(day, case_name=name)
    except (ValueError, FileNotFoundError) as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(f"[bold green]Captured[/bold green] replay case for [cyan]{day}[/cyan] → {case_dir}")


@hooks_app.command("install")
def hooks_install_cmd(
    agent: str = typer.Option("claude", "--agent", help="Target agent: claude, codex, or all."),
    events: str = typer.Option("session,prompt", "--events", help="Comma-separated events (e.g. session,prompt)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview hook configuration without writing files."),
) -> None:
    """Idempotently install tacit-hook entries for Claude Code and/or Codex."""
    import json

    from tacit.hooks.installer import install_hooks

    events_list = [e.strip() for e in events.split(",") if e.strip()]
    try:
        res = install_hooks(agent=agent, events=events_list, dry_run=dry_run)
    except (ValueError, RuntimeError) as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    title = "Tacit Hooks Install (Dry Run)" if dry_run else "Tacit Hooks Install"
    table = Table(title=title, box=box.ROUNDED)
    table.add_column("Agent", style="bold")
    table.add_column("Action")
    table.add_column("Events")
    table.add_column("Path", overflow="fold")
    table.add_column("Backup", overflow="fold")

    targets = res.get("targets") or {}
    for target_name, info in targets.items():
        action = "preview" if dry_run else ("written" if info.get("written") else "skipped")
        ev_str = ", ".join(str(e) for e in (info.get("events") or [])) or "—"
        table.add_row(
            str(target_name),
            action,
            ev_str,
            str(info.get("path") or ""),
            str(info.get("backup_path") or "—"),
        )

    console.print(table)
    if dry_run:
        for target_name, info in targets.items():
            preview_json = json.dumps(info.get("preview") or {}, ensure_ascii=False, indent=2)
            console.print(Panel(preview_json, title=f"{target_name} preview", border_style="cyan"))


@hooks_app.command("uninstall")
def hooks_uninstall_cmd(
    agent: str = typer.Option("all", "--agent", help="Target agent: claude, codex, or all."),
) -> None:
    """Remove tacit-hook entries from Claude Code and/or Codex configs."""
    from tacit.hooks.installer import uninstall_hooks

    try:
        res = uninstall_hooks(agent=agent)
    except ValueError as exc:
        console.print(f"[bold red]Error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    table = Table(title="Tacit Hooks Uninstall", box=box.ROUNDED)
    table.add_column("Agent", style="bold")
    table.add_column("Existed")
    table.add_column("Removed", justify="right")
    table.add_column("Path", overflow="fold")
    table.add_column("Backup / Error", overflow="fold")

    for target_name, info in (res.get("targets") or {}).items():
        note = str(info.get("error") or info.get("backup_path") or "—")
        table.add_row(
            str(target_name),
            "yes" if info.get("existed") else "no",
            str(info.get("removed_count") or 0),
            str(info.get("path") or ""),
            note,
        )
    console.print(table)


@hooks_app.command("status")
def hooks_status_cmd() -> None:
    """Show hook installation status, kill-switch flags, 24h injections, and p95 latency."""
    from tacit.hooks.installer import hooks_status

    db = TacitDB()
    info = hooks_status(db=db)

    summary = Table(title="Tacit Hooks Status", box=box.ROUNDED, show_header=False)
    summary.add_column("Key", style="bold cyan")
    summary.add_column("Value")
    summary.add_row("Enabled", "[green]yes[/green]" if info.get("enabled") else "[yellow]no[/yellow]")
    summary.add_row("Config Enabled", "yes" if info.get("config_enabled") else "no")
    summary.add_row("Collection Paused", "yes" if info.get("collection_paused") else "no")
    summary.add_row("Disabled File", "yes" if info.get("disabled_file") else "no")
    summary.add_row("PreTool Guard", "yes" if info.get("pretool_guard") else "no")
    summary.add_row("Min Score", f"{float(info.get('min_score') or 0.0):.2f}")
    excluded = ", ".join(str(p) for p in (info.get("excluded_projects") or [])) or "—"
    summary.add_row("Excluded Projects", excluded)
    summary.add_row("Injections (24h)", str(info.get("injections_24h", 0)))
    summary.add_row("p95 Latency", f"{int(info.get('p95_latency_ms', 0))} ms")
    summary.add_row("Pending Log Lines", str(info.get("pending_log_lines", 0)))
    summary.add_row("Hook Binary", str(info.get("hook_binary") or "not found"))
    summary.add_row("Ephemeral uvx", "[yellow]yes[/yellow]" if info.get("ephemeral_uvx") else "no")
    console.print(summary)

    agent_table = Table(title="Installed Hook Agents", box=box.ROUNDED)
    agent_table.add_column("Agent", style="bold")
    agent_table.add_column("Installed")
    agent_table.add_column("Events")
    agent_table.add_column("Path", overflow="fold")
    agent_table.add_column("Notes", overflow="fold")

    for name, data in (info.get("agents") or {}).items():
        installed = "[green]yes[/green]" if data.get("installed") else "[dim]no[/dim]"
        ev_str = ", ".join(str(e) for e in (data.get("events") or [])) or "—"
        note = str(data.get("error") or "") or ("—" if data.get("existed") else "missing file")
        agent_table.add_row(str(name), installed, ev_str, str(data.get("path") or ""), note)
    console.print(agent_table)


@hooks_app.command("doctor")
def hooks_doctor_cmd() -> None:
    """Run sample payloads for all 3 hook events and verify output validity and latency."""
    from tacit.hooks.installer import hooks_doctor

    report = hooks_doctor()
    table = Table(title="Tacit Hooks Doctor", box=box.ROUNDED)
    table.add_column("Check", style="bold")
    table.add_column("Status")
    table.add_column("Detail", overflow="fold")

    for item in report.get("checks") or []:
        st = str(item.get("status") or "unknown")
        color = "green" if st == "ok" else "red"
        table.add_row(str(item.get("name") or ""), f"[{color}]{st}[/{color}]", str(item.get("detail") or ""))

    console.print(table)
    overall = "[bold green]OK[/bold green]" if report.get("ok") else "[bold red]FAILED[/bold red]"
    console.print(
        f"Hooks doctor {overall} · home=[cyan]{report.get('home')}[/cyan] · "
        f"db={'yes' if report.get('db_exists') else 'no'} · "
        f"binary={report.get('hook_binary') or 'not found'}"
    )
    if not report.get("ok"):
        raise typer.Exit(code=1)


@hooks_app.command("preview")
def hooks_preview_cmd(
    project: str = typer.Option("", "--project", help="Project name or directory path."),
    event: str = typer.Option("session-start", "--event", help="Hook event: session-start, prompt, or pretool."),
    prompt: str = typer.Option("", "--prompt", help="Prompt text (or Bash command for pretool)."),
) -> None:
    """Dry-run preview of the exact <tacit-memory> injection without mutating session state."""
    from tacit.hooks.installer import preview_injection

    clean_event = (event or "session-start").strip().lower()
    if clean_event not in {"session-start", "prompt", "pretool"}:
        console.print(
            f"[bold red]Error:[/bold red] Invalid event '{event}'. Choose session-start, prompt, or pretool."
        )
        raise typer.Exit(code=1)

    res = preview_injection(project=project, event=clean_event, prompt=prompt)
    matched = bool(res.get("matched"))
    header = (
        f"event={clean_event} · project={project or '(none)'} · "
        f"matched={'yes' if matched else 'no'} · "
        f"items={len(res.get('item_ids') or [])} · "
        f"chars={int(res.get('chars') or 0)} · "
        f"latency={int(res.get('latency_ms') or 0)}ms"
    )
    body = str(res.get("context") or "") or "[dim]No memory injection matched for this input.[/dim]"
    console.print(Panel(body, title=f"Hook Preview ({header})", border_style="green" if matched else "dim"))


if __name__ == "__main__":
    app()
