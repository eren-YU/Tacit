"""Editorial content shipper for articles, strategies, and Wrapped reports."""

from __future__ import annotations

import html
import os
import re
from pathlib import Path

from tacit.core.schemas import ProposalCard, WrappedReport

_INVALID_SLUG_CHARS = re.compile(r"[^a-z0-9_-]+")
_MULTI_HYPHEN = re.compile(r"-{2,}")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
_ORDERED_LI_RE = re.compile(r"^\d+\.\s+(.*)$")
_UNORDERED_LI_RE = re.compile(r"^[-*+]\s+(.*)$")
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
_HR_RE = re.compile(r"^([-*_])\1{2,}\s*$")
_TABLE_SEP_RE = re.compile(r"^\|?[\s:\-|]+\|?$")

_SAFE_LINK_PREFIXES = ("https://", "http://", "mailto:", "#")

_EDITORIAL_CSS = """
:root {
  --paper: #f7f3eb;
  --paper-deep: #efe8da;
  --card: #fcfaf5;
  --ink: #1f1d1a;
  --ink-soft: #5f564b;
  --rule: #d9cfc1;
  --accent: #9a4a2e;
  --accent-soft: #f0dfd5;
  --sage: #385947;
  --sage-soft: #dfebe4;
  --mono: ui-monospace, "SF Mono", "JetBrains Mono", Menlo, Consolas, monospace;
  --serif: "Iowan Old Style", "Palatino Linotype", "Book Antiqua", Georgia, serif;
  --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Helvetica, Arial, sans-serif;
}

* { box-sizing: border-box; }

body {
  margin: 0;
  padding: 0;
  background: var(--paper);
  color: var(--ink);
  font-family: var(--serif);
  font-size: 18px;
  line-height: 1.72;
  -webkit-font-smoothing: antialiased;
}

.sheet {
  max-width: 780px;
  margin: 48px auto;
  padding: 56px 60px;
  background: var(--card);
  border: 1px solid var(--rule);
  border-radius: 6px;
  box-shadow: 0 18px 44px rgba(31, 29, 26, 0.06);
}

@media (max-width: 720px) {
  .sheet {
    margin: 0;
    padding: 32px 22px;
    border-radius: 0;
    border-left: none;
    border-right: none;
  }
}

.eyebrow {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  font-family: var(--sans);
  font-size: 12px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--ink-soft);
  margin-bottom: 18px;
}

.badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border-radius: 999px;
  font-family: var(--sans);
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  border: 1px solid var(--rule);
  background: var(--paper-deep);
  color: var(--ink);
}

.badge-score {
  background: var(--sage-soft);
  border-color: rgba(56, 89, 71, 0.25);
  color: var(--sage);
  font-family: var(--mono);
}

.badge-accent {
  background: var(--accent-soft);
  border-color: rgba(154, 74, 46, 0.25);
  color: var(--accent);
}

h1, h2, h3, h4 {
  font-family: var(--serif);
  color: var(--ink);
  font-weight: 600;
  letter-spacing: -0.015em;
  line-height: 1.24;
}

h1.doc-title {
  font-size: 2.25rem;
  margin: 0 0 18px 0;
}

.claim {
  margin: 0 0 28px 0;
  padding: 16px 20px;
  border-left: 3px solid var(--accent);
  background: var(--paper);
  font-style: italic;
  color: var(--ink);
  font-size: 1.05rem;
}

.meta-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 18px;
  padding: 14px 0;
  margin-bottom: 34px;
  border-top: 1px solid var(--rule);
  border-bottom: 1px solid var(--rule);
  font-family: var(--sans);
  font-size: 13px;
  color: var(--ink-soft);
}

.meta-strip strong {
  color: var(--ink);
  font-weight: 600;
}

article h1 { font-size: 1.8rem; margin-top: 2rem; }
article h2 {
  font-size: 1.42rem;
  margin-top: 2.1rem;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--rule);
}
article h3 { font-size: 1.16rem; margin-top: 1.6rem; }
article h4 { font-size: 1rem; margin-top: 1.3rem; font-family: var(--sans); }

p { margin: 0 0 1.15em 0; }

ul, ol {
  margin: 0 0 1.25em 0;
  padding-left: 1.4em;
}

li { margin-bottom: 0.42em; }

blockquote {
  margin: 1.4em 0;
  padding: 10px 18px;
  border-left: 3px solid var(--rule);
  color: var(--ink-soft);
  background: rgba(239, 232, 218, 0.45);
}

code {
  font-family: var(--mono);
  font-size: 0.85em;
  background: var(--paper-deep);
  padding: 2px 5px;
  border-radius: 3px;
}

pre {
  background: #23201c;
  color: #f4eee4;
  padding: 16px 18px;
  border-radius: 6px;
  overflow-x: auto;
  line-height: 1.5;
  margin: 1.4em 0;
}

pre code {
  background: transparent;
  padding: 0;
  color: inherit;
  font-size: 13.5px;
}

a {
  color: var(--accent);
  text-decoration: underline;
  text-decoration-thickness: 1px;
  text-underline-offset: 2px;
}

hr {
  border: 0;
  border-top: 1px solid var(--rule);
  margin: 2rem 0;
}

table {
  width: 100%;
  border-collapse: collapse;
  margin: 1.4em 0;
  font-family: var(--sans);
  font-size: 14px;
}

th, td {
  text-align: left;
  padding: 10px 12px;
  border-bottom: 1px solid var(--rule);
  vertical-align: top;
}

th {
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--ink-soft);
  background: var(--paper);
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
  gap: 12px;
  margin: 24px 0 32px 0;
}

.kpi-card {
  background: var(--paper);
  border: 1px solid var(--rule);
  border-radius: 6px;
  padding: 14px 16px;
}

.kpi-label {
  font-family: var(--sans);
  font-size: 11px;
  text-transform: uppercase;
  letter-spacing: 0.07em;
  color: var(--ink-soft);
  margin-bottom: 4px;
}

.kpi-value {
  font-family: var(--mono);
  font-size: 1.45rem;
  font-weight: 700;
  color: var(--ink);
}

.bar-list {
  display: flex;
  flex-direction: column;
  gap: 9px;
  margin: 16px 0 28px 0;
}

.bar-row {
  display: grid;
  grid-template-columns: 140px 1fr 78px;
  align-items: center;
  gap: 12px;
  font-family: var(--sans);
  font-size: 13px;
}

.bar-track {
  height: 10px;
  background: var(--paper-deep);
  border-radius: 999px;
  overflow: hidden;
}

.bar-fill {
  height: 100%;
  background: var(--accent);
  border-radius: 999px;
}

.bar-fill.sage { background: var(--sage); }

.bar-num {
  text-align: right;
  font-family: var(--mono);
  font-size: 12px;
  color: var(--ink-soft);
}

.spark-grid {
  display: flex;
  align-items: flex-end;
  gap: 6px;
  height: 110px;
  padding: 12px 10px 6px 10px;
  background: var(--paper);
  border: 1px solid var(--rule);
  border-radius: 6px;
  margin: 14px 0 28px 0;
}

.spark-col {
  flex: 1;
  min-width: 14px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: flex-end;
  height: 100%;
  gap: 4px;
}

.spark-bar {
  width: 100%;
  background: var(--accent);
  border-radius: 3px 3px 0 0;
  min-height: 2px;
}

.spark-day {
  font-family: var(--mono);
  font-size: 9px;
  color: var(--ink-soft);
  white-space: nowrap;
}

.highlight-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 12px;
  margin: 14px 0 28px 0;
}

.highlight-card {
  border: 1px solid var(--rule);
  background: var(--paper);
  border-radius: 6px;
  padding: 14px 16px;
}

.highlight-metric {
  font-family: var(--mono);
  font-size: 1.15rem;
  font-weight: 700;
  color: var(--accent);
  margin: 4px 0;
}

.doc-footer {
  margin-top: 44px;
  padding-top: 16px;
  border-top: 1px solid var(--rule);
  font-family: var(--sans);
  font-size: 12px;
  color: var(--ink-soft);
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
""".strip()


def _safe_slug(raw: str, fallback: str) -> str:
    cleaned = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    if cleaned.lower().endswith((".md", ".html")):
        cleaned = cleaned.rsplit(".", 1)[0]
    cleaned = cleaned.replace("..", " ").strip().lower()
    cleaned = re.sub(r"[\s.]+", "-", cleaned)
    cleaned = _INVALID_SLUG_CHARS.sub("", cleaned)
    cleaned = _MULTI_HYPHEN.sub("-", cleaned).strip("-_")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned[:72].strip("-_") or fallback


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _render_inline(text: str) -> str:
    """Escape text and safely render inline Markdown constructs."""
    escaped = html.escape(text, quote=True)
    code_tokens: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        idx = len(code_tokens)
        code_tokens.append(f"<code>{match.group(1)}</code>")
        return f"\x00CODE{idx}\x00"

    escaped = _INLINE_CODE_RE.sub(_stash_code, escaped)

    def _safe_link(match: re.Match[str]) -> str:
        label = match.group(1)
        url = html.unescape(match.group(2)).strip()
        if any(url.lower().startswith(prefix) for prefix in _SAFE_LINK_PREFIXES):
            safe_url = html.escape(url, quote=True)
            return f'<a href="{safe_url}" rel="noopener noreferrer">{label}</a>'
        return label

    escaped = _LINK_RE.sub(_safe_link, escaped)
    escaped = _BOLD_RE.sub(r"<strong>\1</strong>", escaped)
    escaped = _ITALIC_RE.sub(r"<em>\1</em>", escaped)

    for idx, token in enumerate(code_tokens):
        escaped = escaped.replace(f"\x00CODE{idx}\x00", token)
    return escaped


def _markdown_to_html(markdown: str) -> str:
    """Minimal, XSS-safe Markdown-to-HTML renderer for editorial exports."""
    lines = markdown.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        if stripped.startswith("```"):
            lang = re.sub(r"[^a-zA-Z0-9_-]", "", stripped[3:].strip())
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            cls = f' class="language-{lang}"' if lang else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(code_lines))}</code></pre>")
            continue

        if _HR_RE.match(stripped):
            out.append("<hr />")
            i += 1
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            out.append(f"<h{level}>{_render_inline(heading_match.group(2).strip())}</h{level}>")
            i += 1
            continue

        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                quote_lines.append(lines[i].strip()[1:].lstrip())
                i += 1
            inner = "<br />".join(_render_inline(q) for q in quote_lines)
            out.append(f"<blockquote><p>{inner}</p></blockquote>")
            continue

        if "|" in stripped and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1].strip()) and "-" in lines[i + 1]:
            header_cells = [c.strip() for c in stripped.strip("|").split("|")]
            i += 2
            body_rows: list[list[str]] = []
            while i < n and "|" in lines[i].strip() and lines[i].strip():
                body_rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            thead = "".join(f"<th>{_render_inline(c)}</th>" for c in header_cells)
            tbody = "".join(
                "<tr>" + "".join(f"<td>{_render_inline(c)}</td>" for c in row) + "</tr>"
                for row in body_rows
            )
            out.append(f"<table><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table>")
            continue

        if _UNORDERED_LI_RE.match(stripped):
            items: list[str] = []
            while i < n:
                m = _UNORDERED_LI_RE.match(lines[i].strip())
                if not m:
                    break
                items.append(f"<li>{_render_inline(m.group(1))}</li>")
                i += 1
            out.append(f"<ul>{''.join(items)}</ul>")
            continue

        if _ORDERED_LI_RE.match(stripped):
            items = []
            while i < n:
                m = _ORDERED_LI_RE.match(lines[i].strip())
                if not m:
                    break
                items.append(f"<li>{_render_inline(m.group(1))}</li>")
                i += 1
            out.append(f"<ol>{''.join(items)}</ol>")
            continue

        para_lines: list[str] = []
        while i < n:
            cur = lines[i]
            cs = cur.strip()
            if (
                not cs
                or cs.startswith(("```", ">"))
                or _HEADING_RE.match(cur)
                or _HR_RE.match(cs)
                or _UNORDERED_LI_RE.match(cs)
                or _ORDERED_LI_RE.match(cs)
            ):
                break
            para_lines.append(cs)
            i += 1
        out.append(f"<p>{_render_inline(' '.join(para_lines))}</p>")

    return "\n".join(out)


def _format_proposal_markdown(proposal: ProposalCard) -> str:
    body = proposal.artifact_markdown.strip()
    date_str = proposal.created_at[:10] if proposal.created_at else ""
    if body.startswith("---"):
        return body + "\n"
    meta_lines = [
        "---",
        f"title: {proposal.title}",
        f"type: {proposal.proposal_type}",
        f"score: {proposal.red_team_score:.1f}",
        f"project: {proposal.project}",
        f"date: {date_str}",
        "---",
        "",
    ]
    return "\n".join(meta_lines) + body + "\n"


def render_editorial_html(proposal: ProposalCard) -> str:
    """Render a standalone warm-paper editorial HTML document for a proposal."""
    date_str = proposal.created_at[:10] if proposal.created_at else "undated"
    title_html = html.escape(proposal.title)
    type_html = html.escape(proposal.proposal_type.upper())
    score_html = f"{proposal.red_team_score:.1f} / 10"
    project_html = html.escape(proposal.project or "Cross-project")
    scarcity_html = html.escape(proposal.scarcity_tag or "High Signal")
    leverage_html = html.escape(proposal.estimated_leverage or "Compound")
    claim_html = html.escape(proposal.sharp_claim)
    body_html = _markdown_to_html(proposal.artifact_markdown)

    why_block = ""
    if proposal.why_survived:
        why_block = (
            f'<section style="margin-top:32px;padding:16px 20px;background:var(--paper);'
            f'border:1px solid var(--rule);border-radius:6px;">'
            f'<div class="kpi-label">Why It Survived Red-Team Review</div>'
            f'<p style="margin:6px 0 0 0;font-size:0.95rem;">{html.escape(proposal.why_survived)}</p>'
            f"</section>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title_html} — Tacit Editorial Export</title>
  <style>{_EDITORIAL_CSS}</style>
</head>
<body>
  <main class="sheet">
    <div class="eyebrow">
      <span class="badge badge-accent">{type_html}</span>
      <span class="badge badge-score">SCORE {score_html}</span>
      <span class="badge">{scarcity_html}</span>
      <span>{html.escape(date_str)}</span>
    </div>
    <h1 class="doc-title">{title_html}</h1>
    {f'<p class="claim">{claim_html}</p>' if proposal.sharp_claim else ''}
    <div class="meta-strip">
      <span><strong>Project:</strong> {project_html}</span>
      <span><strong>Leverage:</strong> {leverage_html}</span>
      <span><strong>Anchors:</strong> {len(proposal.anchor_event_ids)} verified traces</span>
      <span><strong>Pack:</strong> {html.escape(proposal.pack_id)}</span>
    </div>
    <article>
      {body_html}
    </article>
    {why_block}
    <footer class="doc-footer">
      <span>Forged locally by Tacit Cognitive Work OS</span>
      <span>ID: {html.escape(proposal.proposal_id)}</span>
    </footer>
  </main>
</body>
</html>
"""


def ship_content(
    proposal: ProposalCard,
    export_dir: str,
    fmt: str = "md",
) -> list[str]:
    """Export an article or strategy proposal as Markdown and/or editorial HTML."""
    mode = fmt.strip().lower()
    if mode not in {"md", "html", "both"}:
        raise ValueError(f"Unsupported export format '{fmt}'. Expected 'md', 'html', or 'both'.")
    if not export_dir or not export_dir.strip():
        raise ValueError("A valid export_dir is required.")

    root = Path(export_dir.strip()).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)

    safe_id = re.sub(r"[^a-z0-9]+", "", proposal.proposal_id.lower())[:8] or "export"
    stem = _safe_slug(proposal.artifact_name or proposal.title, f"{proposal.proposal_type}-{safe_id}")
    written: list[str] = []

    if mode in {"md", "both"}:
        md_path = (root / f"{stem}.md").resolve()
        if not md_path.is_relative_to(root):
            raise ValueError(f"Unsafe Markdown export path: {md_path}")
        _atomic_write_text(md_path, _format_proposal_markdown(proposal))
        written.append(str(md_path))

    if mode in {"html", "both"}:
        html_path = (root / f"{stem}.html").resolve()
        if not html_path.is_relative_to(root):
            raise ValueError(f"Unsafe HTML export path: {html_path}")
        _atomic_write_text(html_path, render_editorial_html(proposal))
        written.append(str(html_path))

    return written


def export_wrapped_markdown(report: WrappedReport) -> str:
    """Render a Wrapped report as structured Markdown."""
    lines: list[str] = [
        f"# Tacit Wrapped — {report.period_label}",
        "",
        f"> Window: `{report.window_start[:10]}` to `{report.window_end[:10]}` · Generated `{report.generated_at}`",
        "",
    ]
    if report.headline_campaign:
        lines.extend([f"**Headline Campaign:** {report.headline_campaign}", ""])
    if report.narrative_summary:
        lines.extend([report.narrative_summary, ""])

    lines.extend(
        [
            "## Key Metrics",
            "",
            "| Metric | Value |",
            "| --- | --- |",
            f"| Trace Events | {report.total_events:,} |",
            f"| Intent Episodes | {report.total_episodes:,} |",
            f"| Dead-Ends Mapped | {report.total_dead_ends_mapped:,} |",
            f"| Git Commits | {report.total_commits:,} |",
            f"| Failures Recovered | {report.total_failures_recovered:,} |",
            f"| Tokens Burned | {report.tokens_burned:,} |",
            f"| Candidates Intercepted | {report.candidates_intercepted:,} |",
            f"| Skills Forged | {report.skills_forged:,} |",
            f"| Articles Drafted | {report.articles_drafted:,} |",
            f"| Strategies Surfaced | {report.strategies_surfaced:,} |",
            f"| Compression Ratio | {report.compression_label or '—'} |",
            "",
        ]
    )

    if report.highlights:
        lines.extend(["## Highlights", ""])
        for hl in report.highlights:
            proj = f" (`{hl.project}`)" if hl.project else ""
            lines.append(f"- **{hl.label} — {hl.title}** [{hl.metric}]{proj}: {hl.detail}")
        lines.append("")

    if report.source_distribution:
        lines.extend(["## Source Distribution", "", "| Source | Count | Share |", "| --- | --- | --- |"])
        for row in report.source_distribution:
            lines.append(
                f"| `{row.get('source', '')}` | {row.get('count', 0)} | {float(row.get('pct', 0)):.1f}% |"
            )
        lines.append("")

    if report.project_distribution:
        lines.extend(
            ["## Project Distribution", "", "| Project | Events | Dead-Ends | Share |", "| --- | --- | --- | --- |"]
        )
        for row in report.project_distribution:
            lines.append(
                f"| `{row.get('project', '')}` | {row.get('count', 0)} | {row.get('dead_ends', 0)} | {float(row.get('pct', 0)):.1f}% |"
            )
        lines.append("")

    if report.daily_intensity:
        lines.extend(
            ["## Daily Intensity", "", "| Day | Events | Errors | Commits |", "| --- | --- | --- | --- |"]
        )
        for row in report.daily_intensity:
            lines.append(
                f"| {row.get('day', '')} | {row.get('events', 0)} | {row.get('errors', 0)} | {row.get('commits', 0)} |"
            )
        lines.append("")

    if report.top_invariants:
        lines.extend(["## Top Invariants Learned", ""])
        for inv in report.top_invariants:
            lines.append(f"- {inv}")
        lines.append("")

    if report.shipped_assets:
        lines.extend(["## Assets", "", "| Title | Type | Score | Status | Project |", "| --- | --- | --- | --- | --- |"])
        for asset in report.shipped_assets:
            score = float(asset.get("score", 0))
            lines.append(
                f"| {asset.get('title', '')} | `{asset.get('type', '')}` | {score:.1f} | `{asset.get('status', '')}` | `{asset.get('project', '')}` |"
            )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_wrapped_html(report: WrappedReport) -> str:
    """Render a standalone warm-paper editorial HTML Wrapped report."""
    title = html.escape(f"Tacit Wrapped — {report.period_label}")
    window = html.escape(f"{report.window_start[:10]} → {report.window_end[:10]}")

    kpis = [
        ("Events", f"{report.total_events:,}"),
        ("Episodes", f"{report.total_episodes:,}"),
        ("Dead-Ends", f"{report.total_dead_ends_mapped:,}"),
        ("Commits", f"{report.total_commits:,}"),
        ("Intercepted", f"{report.candidates_intercepted:,}"),
        ("Assets", f"{report.skills_forged + report.articles_drafted + report.strategies_surfaced:,}"),
        ("Tokens", f"{report.tokens_burned:,}"),
        ("Compression", report.compression_label or "—"),
    ]
    kpi_html = "".join(
        f'<div class="kpi-card"><div class="kpi-label">{html.escape(label)}</div>'
        f'<div class="kpi-value">{html.escape(val)}</div></div>'
        for label, val in kpis
    )

    highlights_html = ""
    if report.highlights:
        cards = "".join(
            f'<div class="highlight-card">'
            f'<div class="kpi-label">{html.escape(h.label)}</div>'
            f'<div class="highlight-metric">{html.escape(h.metric)}</div>'
            f'<strong>{html.escape(h.title)}</strong>'
            f'<p style="margin:6px 0 0 0;font-family:var(--sans);font-size:13px;color:var(--ink-soft);">'
            f'{html.escape(h.detail)}</p></div>'
            for h in report.highlights
        )
        highlights_html = f'<h2>Highlights</h2><div class="highlight-grid">{cards}</div>'

    source_html = ""
    if report.source_distribution:
        rows = "".join(
            f'<div class="bar-row">'
            f'<span><code>{html.escape(str(r.get("source", "")))}</code></span>'
            f'<div class="bar-track"><div class="bar-fill" style="width:{min(100.0, max(0.0, float(r.get("pct", 0)))):.1f}%"></div></div>'
            f'<span class="bar-num">{int(r.get("count", 0))} · {float(r.get("pct", 0)):.0f}%</span>'
            f"</div>"
            for r in report.source_distribution
        )
        source_html = f'<h2>Source Distribution</h2><div class="bar-list">{rows}</div>'

    project_html = ""
    if report.project_distribution:
        rows = "".join(
            f'<div class="bar-row">'
            f'<span>{html.escape(str(r.get("project", "") or "unscoped"))}</span>'
            f'<div class="bar-track"><div class="bar-fill sage" style="width:{min(100.0, max(0.0, float(r.get("pct", 0)))):.1f}%"></div></div>'
            f'<span class="bar-num">{int(r.get("count", 0))} · {int(r.get("dead_ends", 0))} DE</span>'
            f"</div>"
            for r in report.project_distribution
        )
        project_html = f'<h2>Project Gravity</h2><div class="bar-list">{rows}</div>'

    daily_html = ""
    if report.daily_intensity:
        peak = max((int(d.get("events", 0)) for d in report.daily_intensity), default=1) or 1
        cols = "".join(
            f'<div class="spark-col" title="{html.escape(str(d.get("day", "")))}: {int(d.get("events", 0))} events, {int(d.get("errors", 0))} errors, {int(d.get("commits", 0))} commits">'
            f'<div class="spark-bar" style="height:{max(4.0, (int(d.get("events", 0)) / peak) * 76.0):.1f}px"></div>'
            f'<span class="spark-day">{html.escape(str(d.get("day", ""))[5:])}</span>'
            f"</div>"
            for d in report.daily_intensity
        )
        daily_html = f'<h2>Daily Intensity</h2><div class="spark-grid">{cols}</div>'

    invariants_html = ""
    if report.top_invariants:
        items = "".join(f"<li>{html.escape(inv)}</li>" for inv in report.top_invariants)
        invariants_html = f"<h2>Top Invariants Learned</h2><ul>{items}</ul>"

    assets_html = ""
    if report.shipped_assets:
        rows = "".join(
            f"<tr><td>{html.escape(str(a.get('title', '')))}</td>"
            f"<td><code>{html.escape(str(a.get('type', '')))}</code></td>"
            f"<td>{float(a.get('score', 0)):.1f}</td>"
            f"<td><code>{html.escape(str(a.get('status', '')))}</code></td>"
            f"<td>{html.escape(str(a.get('project', '')))}</td></tr>"
            for a in report.shipped_assets
        )
        assets_html = (
            "<h2>Refined Assets</h2>"
            "<table><thead><tr><th>Title</th><th>Type</th><th>Score</th><th>Status</th><th>Project</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>"
        )

    campaign_html = (
        f'<p class="claim">{html.escape(report.headline_campaign)}</p>'
        if report.headline_campaign
        else ""
    )
    summary_html = (
        f"<p>{html.escape(report.narrative_summary)}</p>" if report.narrative_summary else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title}</title>
  <style>{_EDITORIAL_CSS}</style>
</head>
<body>
  <main class="sheet">
    <div class="eyebrow">
      <span class="badge badge-accent">WRAPPED REPORT</span>
      <span class="badge">{window}</span>
    </div>
    <h1 class="doc-title">{title}</h1>
    {campaign_html}
    {summary_html}
    <div class="kpi-grid">{kpi_html}</div>
    {highlights_html}
    {daily_html}
    {source_html}
    {project_html}
    {invariants_html}
    {assets_html}
    <footer class="doc-footer">
      <span>Tacit Local-First Cognitive Work OS</span>
      <span>Generated {html.escape(report.generated_at)}</span>
    </footer>
  </main>
</body>
</html>
"""


def export_wrapped_html(report: WrappedReport, export_dir: str) -> str:
    """Write a standalone editorial HTML Wrapped report safely inside export_dir."""
    if not export_dir or not export_dir.strip():
        raise ValueError("A valid export_dir is required.")
    root = Path(export_dir.strip()).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    slug = _safe_slug(f"tacit-wrapped-{report.period_label}", "tacit-wrapped")
    out_path = (root / f"{slug}.html").resolve()
    if not out_path.is_relative_to(root):
        raise ValueError(f"Unsafe wrapped export path: {out_path}")
    _atomic_write_text(out_path, render_wrapped_html(report))
    return str(out_path)
