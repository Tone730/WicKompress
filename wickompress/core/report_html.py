"""Self-contained HTML reports for compression runs.

The output is a single document with an embedded ``<style>`` block - no
JavaScript, no web fonts and no external URLs - so it can be opened from disk
even without a network connection.  Every value that originates from a file
name, a strategy or a report is passed through :func:`html.escape` before it
enters the markup.
"""

from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .models import CompressionResult
from .report import summary
from .utils import human_size, percent

_CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body {
  margin: 0;
  padding: 32px;
  background: #0e1420;
  color: #e7edf8;
  font: 14px/1.5 "Segoe UI", "Segoe UI Variable Text", Tahoma, sans-serif;
}
.wrap { max-width: 1120px; margin: 0 auto; }
header { border-bottom: 1px solid #2a344a; padding-bottom: 20px; margin-bottom: 24px; }
.brand { color: #ff8a5b; font-size: 11px; font-weight: 700; letter-spacing: 2px; }
h1 { margin: 6px 0 4px; font-size: 26px; font-weight: 700; }
.meta { color: #8b98ad; font-size: 12px; }
.cards { display: flex; flex-wrap: wrap; gap: 14px; margin-bottom: 28px; }
.card {
  flex: 1 1 170px; background: #182031; border: 1px solid #2a344a;
  border-left: 3px solid #ff8a5b; border-radius: 10px; padding: 14px 16px;
}
.card .label { color: #8b98ad; font-size: 11px; letter-spacing: 1px; text-transform: uppercase; }
.card .value { margin-top: 6px; font: 600 22px/1.2 Consolas, "Cascadia Mono", monospace; }
.card.mint { border-left-color: #5fd6a0; }
.card.mint .value { color: #5fd6a0; }
.card.coral .value { color: #ff8a5b; }
.panel { background: #182031; border: 1px solid #2a344a; border-radius: 10px; padding: 18px; }
h2 { margin: 0 0 14px; font-size: 15px; letter-spacing: .5px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th {
  text-align: left; color: #8b98ad; font-size: 11px; letter-spacing: 1px;
  text-transform: uppercase; padding: 8px 10px; border-bottom: 1px solid #2a344a;
}
td { padding: 10px; border-bottom: 1px solid #2a344a; vertical-align: middle; }
tr:last-child td { border-bottom: none; }
.file { font-weight: 600; word-break: break-all; }
.mono { font-family: Consolas, "Cascadia Mono", monospace; color: #8b98ad; }
.pill {
  display: inline-block; padding: 3px 9px; border-radius: 999px;
  font-size: 10px; font-weight: 700; letter-spacing: 1px;
  background: #182031; color: #8b98ad; border: 1px solid #2a344a;
}
.pill.ok { color: #5fd6a0; border-color: #5fd6a0; }
.pill.fail { color: #ff8a5b; border-color: #ff8a5b; }
.bar { display: inline-block; width: 110px; height: 7px; border-radius: 4px;
       background: #0e1420; vertical-align: middle; overflow: hidden; }
.bar .fill { display: block; height: 100%; border-radius: 4px; background: #ff8a5b; }
.bar .fill.lossless { background: #5fd6a0; }
.pct { margin-left: 8px; font-family: Consolas, monospace; font-size: 12px; }
.details { margin-top: 24px; }
details {
  background: #182031; border: 1px solid #2a344a; border-radius: 8px;
  margin-bottom: 10px; padding: 10px 14px;
}
summary { cursor: pointer; font-weight: 600; }
summary .count { color: #8b98ad; font-weight: 400; font-size: 12px; }
.detail-body { padding: 12px 2px 4px; }
.message { color: #8b98ad; margin: 0 0 12px; }
.warning { color: #ff8a5b; margin: 10px 0 0; }
footer { color: #8b98ad; font-size: 11px; text-align: center; margin-top: 28px; }
"""


def _esc(value: object) -> str:
    """Escape any dynamic value for use in element text or an attribute."""
    return html.escape(str(value), quote=True)


def _status(result: CompressionResult) -> tuple[str, str]:
    """Return ``(label, css class)`` for a result's status pill."""
    if result.cancelled:
        return "CANCELLED", "fail"
    if not result.ok:
        return "FAIL", "fail"
    if result.dry_run:
        return "DRY RUN", ""
    return "OK", "ok"


def _cards(totals: dict, target: int | None) -> str:
    target_text = human_size(target) if target and target > 0 else "none"
    entries = [
        ("Files", str(totals["files"]), ""),
        ("Succeeded", str(totals["succeeded"]), "mint"),
        ("Lossless", str(totals["lossless"]), "mint"),
        ("Saved", human_size(totals["saved_bytes"]), "coral"),
        ("Reduction", f"{totals['saved_percent']}%", "coral"),
        ("Target", target_text, ""),
    ]
    return "\n".join(
        f'    <div class="card {_esc(kind)}"><div class="label">{_esc(label)}</div>'
        f'<div class="value">{_esc(value)}</div></div>'
        for label, value, kind in entries
    )


def _result_row(result: CompressionResult) -> str:
    label, css = _status(result)
    reduction = percent(result.final_size, result.original_size) if result.ok else 0.0
    width = max(0.0, min(100.0, float(reduction)))
    fill_class = "fill lossless" if result.lossless else "fill"
    bar = (
        f'<span class="bar"><span class="{fill_class}" style="width: {_esc(f"{width:.1f}")}%"></span></span>'
        f'<span class="pct">{_esc(f"{reduction}%")}</span>'
        if result.ok else '<span class="muted">-</span>'
    )
    final = human_size(result.final_size) if result.ok else "-"
    return (
        "      <tr>\n"
        f'        <td><span class="pill {_esc(css)}">{_esc(label)}</span></td>\n'
        f'        <td class="file" title="{_esc(result.input)}">{_esc(result.input.name)}</td>\n'
        f'        <td class="mono">{_esc(human_size(result.original_size))}</td>\n'
        f'        <td class="mono">{_esc(final)}</td>\n'
        f"        <td>{bar}</td>\n"
        f"        <td>{_esc(result.method)}</td>\n"
        f'        <td class="mono">{_esc(len(result.candidates))}</td>\n'
        "      </tr>"
    )


def _candidate_rows(result: CompressionResult) -> str:
    rows = sorted(result.candidates, key=lambda item: item.size)
    if not rows:
        return '        <tr><td colspan="6" class="mono">No candidates were generated.</td></tr>'
    rendered: list[str] = []
    for candidate in rows:
        quality = "-" if candidate.quality is None else str(candidate.quality)
        psnr = "-" if candidate.psnr is None else f"{candidate.psnr} dB"
        rendered.append(
            "        <tr>\n"
            f'          <td class="mono">{_esc(human_size(candidate.size))}</td>\n'
            f"          <td>{_esc('lossless' if candidate.lossless else 'lossy')}</td>\n"
            f"          <td>{_esc(candidate.method)}</td>\n"
            f'          <td class="mono">{_esc(quality)}</td>\n'
            f'          <td class="mono">{_esc(psnr)}</td>\n'
            f"          <td>{_esc(candidate.note)}<br>"
            f'<span class="mono">{_esc(candidate.path)}</span></td>\n'
            "        </tr>"
        )
    return "\n".join(rendered)


def _details(result: CompressionResult) -> str:
    warnings = "".join(
        f'<p class="warning">{_esc(error)}</p>' for error in result.errors
    )
    return (
        "    <details>\n"
        f"      <summary>{_esc(result.input.name)} "
        f'<span class="count">({_esc(len(result.candidates))} candidate(s))</span></summary>\n'
        '      <div class="detail-body">\n'
        f'        <p class="message">{_esc(result.message or "No message recorded.")}</p>\n'
        f'        <p class="message mono">Method: {_esc(result.method)} | '
        f'Lossless: {_esc("yes" if result.lossless else "no")} | '
        f'Output: {_esc(result.output or "-")}</p>\n'
        '        <table class="candidates">\n'
        "          <thead><tr><th>Size</th><th>Kind</th><th>Method</th>"
        "<th>Quality</th><th>PSNR</th><th>Note / path</th></tr></thead>\n"
        "          <tbody>\n"
        f"{_candidate_rows(result)}\n"
        "          </tbody>\n"
        "        </table>\n"
        f"        {warnings}\n"
        "      </div>\n"
        "    </details>"
    )


def render_html(
    results: Iterable[CompressionResult],
    *,
    title: str = "WicKompress report",
    target: int | None = None,
) -> str:
    """Render a complete, self-contained HTML report document."""
    items = list(results)
    totals = summary(items)
    generated = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    rows = "\n".join(_result_row(item) for item in items)
    details = "\n".join(_details(item) for item in items)
    if not rows:
        rows = '      <tr><td colspan="7" class="mono">No files in this run.</td></tr>'

    return "\n".join([
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '  <meta charset="utf-8">',
        '  <meta name="viewport" content="width=device-width, initial-scale=1">',
        f"  <title>{_esc(title)}</title>",
        "  <style>",
        _CSS.strip("\n"),
        "  </style>",
        "</head>",
        "<body>",
        '  <div class="wrap">',
        "    <header>",
        '      <div class="brand">WICOMPRESS / REPORT</div>',
        f"      <h1>{_esc(title)}</h1>",
        f'      <div class="meta">Generated {_esc(generated)}</div>',
        "    </header>",
        '    <section class="cards">',
        _cards(totals, target),
        "    </section>",
        '    <section class="panel">',
        "      <h2>Results</h2>",
        '      <table class="results">',
        "        <thead><tr><th>Status</th><th>File</th><th>Original</th><th>Final</th>"
        "<th>Reduction</th><th>Method</th><th>Tried</th></tr></thead>",
        "        <tbody>",
        rows,
        "        </tbody>",
        "      </table>",
        "    </section>",
        '    <section class="details">',
        "      <h2>Candidate details</h2>",
        details or '    <p class="message">No candidate details recorded.</p>',
        "    </section>",
        f'    <footer>WicKompress HTML report - generated {_esc(generated)}</footer>',
        "  </div>",
        "</body>",
        "</html>",
        "",
    ])


def write_html(
    results: Iterable[CompressionResult],
    path: Path | str,
    *,
    target: int | None = None,
) -> Path:
    """Write an HTML report to ``path`` and return the resulting path."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(render_html(results, target=target), encoding="utf-8")
    return destination


__all__ = ["render_html", "write_html"]
