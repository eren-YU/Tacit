"""Typer + Rich command-line interface for Tacit Cognitive Work OS."""

from __future__ import annotations

import asyncio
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

app = typer.Typer(
    name="tacit",
    help="Tacit — Local-first Personal Cognitive Work OS & Tacit Knowledge Refinery.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()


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
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind host address."),
    port: int = typer.Option(7420, help="Bind port number."),
) -> None:
    """Start the local Tacit FastAPI server and web workspace."""
    console.print(
        Panel.fit(
            f"[bold]Tacit OS[/bold] listening on [cyan]http://{host}:{port}[/cyan]\n"
            f"[dim]Home: {get_tacit_home()}[/dim]",
            border_style="cyan",
        )
    )
    uvicorn.run(create_app(), host=host, port=port, log_level="info")


@app.command()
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


@app.command()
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

    table.add_row("TACIT_HOME", str(get_tacit_home()))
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


@app.command()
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


if __name__ == "__main__":
    app()
