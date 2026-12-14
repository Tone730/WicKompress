"""Plain-language explanations of analysis runs and saved reports.

These helpers turn the dataclasses and JSON reports produced elsewhere in the
core into text a person can act on: what happened, which codec won, whether
anything was degraded, and what to try next.  They are pure functions - no
compression work is performed here.
"""

from __future__ import annotations

import json
from pathlib import Path

from .models import Candidate, CompressionResult
from .pipeline import analyze
from .utils import human_size, percent

_DETECTION_LABELS = {
    "extension": "the filename extension",
    "magic": "magic bytes at the start of the file",
    "content": "a UTF-8 text sniff of the first bytes",
    "fallback": "the binary fallback (no signature or extension matched)",
}


def _target_text(target: int | None) -> str:
    return human_size(target) if target and target > 0 else "no size target"


def _candidate_table(candidates: list[Candidate]) -> str:
    """Return a compact aligned table of tried candidates."""
    if not candidates:
        return "  (none were generated)"

    headers = ["SIZE", "KIND", "METHOD", "NOTE"]
    rows = [
        [
            human_size(candidate.size),
            "lossless" if candidate.lossless else "lossy",
            candidate.method[:26],
            (candidate.note or "-")[:38],
        ]
        for candidate in sorted(candidates, key=lambda item: item.size)
    ]
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def line(cells: list[str]) -> str:
        return "  ".join(cell.ljust(widths[index]) for index, cell in enumerate(cells)).rstrip()

    return "\n".join(
        ["  " + line(headers), "  " + "  ".join("-" * width for width in widths)]
        + ["  " + line(row) for row in rows]
    )


def why_not_smaller(result: CompressionResult, target: int | None = None) -> list[str]:
    """Explain, in concrete terms, what limits further size reduction."""
    effective_target = result.target if target is None else target
    reasons: list[str] = []
    if not result.ok and not result.candidates:
        reasons.append("No strategy produced a candidate; the file type may lack an enabled backend.")
        return reasons

    smallest = min(result.candidates, key=lambda c: c.size, default=None)
    best = smallest
    if result.ok and result.final_size:
        reasons.append(
            f"Smallest produced output was {human_size(result.final_size)} "
            f"({percent(result.final_size, result.original_size)}% of the original)."
        )
    elif best is not None:
        reasons.append(f"Smallest attempt reached {human_size(best.size)} via {best.method}.")

    if effective_target and result.final_size and result.final_size > effective_target:
        reasons.append(
            f"The target is {human_size(effective_target)}; even the best attempt is "
            f"{human_size(result.final_size - effective_target)} over."
        )

    lossy = [c for c in result.candidates if not c.lossless]
    lossless = [c for c in result.candidates if c.lossless]
    if result.lossless and lossless and not lossy:
        reasons.append("Only lossless methods were applicable; bytes cannot be discarded without quality loss.")
    elif result.lossless and lossy and effective_target and result.final_size <= effective_target:
        reasons.append("A lossless result already met the target, so lossy codecs were not needed.")
    elif lossy and not result.lossless:
        reasons.append("Lossy codecs were already used; further reduction would require a lower quality setting or downscaling.")
    if result.method == "Already within target":
        reasons.append("The file already fits; compression would only add work, not value.")
    if result.original_size < 1024:
        reasons.append("Very small files have fixed container/header overhead, limiting savings.")
    if not reasons:
        reasons.append("The winning method is the smallest candidate the available strategies could produce.")
    return reasons


def _suggestions(
    result: CompressionResult,
    target: int | None,
    mode: str | None,
    *,
    already_fits: bool,
) -> list[str]:
    """Build actionable next steps for a result."""
    if result.cancelled:
        return ["Re-run the command to finish this file."]

    if not result.ok:
        tips: list[str] = []
        smallest = min(result.candidates, key=lambda item: item.size, default=None)
        if smallest is not None and target and target > 0:
            roomy = max(smallest.size + 1, int(smallest.size * 1.1))
            tips.append(f"Raise the target to about {human_size(roomy)} if a slightly larger file is acceptable.")
        else:
            tips.append("Raise the target if a slightly larger file is acceptable.")
        tips.extend([
            "Use `lossless` mode if keeping every original byte matters more than hitting the limit.",
            "Use `--split` to spread the file into several parts that each fit the limit.",
            "Pick a different preset (for example `nitro` for a larger limit or `email` for a smaller one).",
        ])
        return tips

    if result.dry_run:
        tips = ["Run the same command without --dry-run to actually write the chosen output."]
    elif already_fits:
        tips = ["No action needed - the file already fits its target."]
    elif mode == "lossless" or result.lossless:
        tips = ["Nothing was degraded; this output is safe to share as-is."]
    else:
        tips = ["Use `lossless` mode if you would rather keep quality and accept a larger file."]

    tips.append("Raise the target if the current limit is too strict for other files in your batch.")
    tips.append("Use `--split` if a single output still needs to fit under a smaller limit.")
    tips.append("Pick a different preset to aim at a different platform limit.")
    return tips


def explain(
    result: CompressionResult,
    *,
    target: int | None = None,
    mode: str | None = None,
) -> str:
    """Explain one :class:`CompressionResult` in plain language.

    ``target`` and ``mode`` override the values recorded on ``result`` when the
    caller wants the outcome judged against different settings.
    """
    effective_target = result.target if target is None else target
    effective_mode = result.mode if mode is None else mode
    name = result.input.name
    target_text = _target_text(effective_target)
    already_fits = result.ok and (
        result.method == "Already within target"
        or bool(effective_target and effective_target > 0
                and result.original_size <= effective_target)
    )

    lines = [
        f"What happened to {name}",
        "-" * (len(name) + 20),
        f"Context: mode `{effective_mode}`, target {target_text}.",
        "",
    ]

    # 1. What happened.
    if result.cancelled:
        lines.append("The run was cancelled, so this file was not processed to completion.")
    elif not result.ok:
        lines.append(f"Compression failed: {result.message.strip() or 'the pipeline reported a failure'}")
    elif already_fits:
        lines.append(
            f"The original was already {human_size(result.original_size)}, so it was kept "
            f"untouched (target {target_text})."
        )
    elif result.dry_run:
        lines.append(
            f"This was a dry run: nothing was written. The plan was to take "
            f"{human_size(result.original_size)} to {human_size(result.final_size)} "
            f"using {result.method}."
        )
    else:
        lines.append(
            f"{human_size(result.original_size)} became {human_size(result.final_size)} - "
            f"{percent(result.final_size, result.original_size)}% smaller - using {result.method}."
        )

    # 2. Which method won and whether it degraded the data.
    lines.append("")
    if result.cancelled or not result.ok:
        lines.append("No output method was selected.")
    else:
        lines.append(f"Winning method: {result.method}.")
        if already_fits:
            lines.append("No re-encoding was needed; the original bytes were preserved (lossless).")
        elif result.lossless:
            lines.append("This is lossless: no quality was traded away.")
        else:
            lines.append("This is lossy: some quality was traded for a smaller file.")

    # 3. Why a lossy candidate was needed, if one was.
    if result.ok and not result.cancelled and not result.lossless and not already_fits:
        lines.append("")
        lossless = [candidate for candidate in result.candidates if candidate.lossless]
        if lossless:
            smallest = min(lossless, key=lambda item: item.size)
            if effective_target and effective_target > 0:
                lines.append(
                    f"Why a lossy candidate was needed: the best lossless attempt "
                    f"({smallest.method}) still measured {human_size(smallest.size)}, above "
                    f"the {human_size(effective_target)} target. A tuned lossy codec was the "
                    "only way to fit."
                )
            else:
                lines.append(
                    f"Why a lossy candidate was needed: the best lossless attempt "
                    f"({smallest.method}) measured {human_size(smallest.size)}, so a tuned "
                    "lossy codec produced something smaller."
                )
        else:
            lines.append(
                "Why a lossy candidate was needed: no lossless strategy produced a usable "
                "alternative, so a tuned lossy codec was chosen."
            )
        psnr = next(
            (c.psnr for c in result.candidates if not c.lossless and c.psnr is not None),
            None,
        )
        if psnr is not None:
            lines.append(
                f"The lossy candidate measured {psnr} dB PSNR (higher is closer to the original)."
            )

    # 4. Everything that was tried.
    lines.extend(["", "Other candidates tried:"])
    lines.append(_candidate_table(result.candidates))

    if result.errors:
        lines.extend(["", "Warnings from strategies:"])
        lines.extend(f"  - {error}" for error in result.errors)

    # 5. Why not smaller?
    lines.extend(["", "Why not smaller:"])
    lines.extend(f"  - {reason}" for reason in why_not_smaller(result, effective_target))

    # 6. Actionable next steps.
    lines.extend(["", "What you can do next:"])
    lines.extend(
        f"  - {tip}"
        for tip in _suggestions(result, effective_target, effective_mode, already_fits=already_fits)
    )
    return "\n".join(lines)


def explain_analysis(path: Path | str) -> str:
    """Explain what :func:`wickompress.core.pipeline.analyze` found for ``path``."""
    info = analyze(Path(path))
    strategy_names = info.get("strategies") or []
    backends = info.get("backends") or {}
    detected_by = str(info.get("detected_by", "fallback"))
    basis = _DETECTION_LABELS.get(detected_by, detected_by)
    lines = [
        f"Analysis of {Path(info.get('file', path)).name}",
        "-" * 60,
        f"Description : {info.get('description', '')}",
        f"Category    : {info.get('category', '?')} (extension: {info.get('extension') or 'none'})",
        f"Size        : {human_size(info.get('size', 0))}",
        "",
        "Strategies that would run:",
    ]
    lines.extend(f"  - {name}" for name in strategy_names)
    if not strategy_names:
        lines.append("  (none - the file would be left alone)")

    lines.extend([
        "",
        "What detection used:",
        f"  - {basis} (reported as '{detected_by}')",
        f"  - the file size ({human_size(info.get('size', 0))})",
        "  - the file extension and up to 64 leading bytes for magic-byte checks",
        "",
        "Backends available to those strategies:",
        f"  ffmpeg        : {backends.get('ffmpeg') or 'unavailable'}",
        f"  ImageMagick   : {backends.get('magick') or 'unavailable'}",
        f"  Pillow        : {'yes' if backends.get('pillow') else 'no'}",
        f"  GUI (tkinter) : {'yes' if backends.get('tkinter') else 'no'}",
        f"  image ready   : {'yes' if backends.get('image_ready') else 'no'}",
    ])
    return "\n".join(lines)


def _result_from_dict(data: dict) -> CompressionResult:
    """Rebuild a :class:`CompressionResult` from ``CompressionResult.as_dict``."""
    candidates = [
        Candidate(
            path=Path(str(item.get("path", ""))),
            size=int(item.get("size", 0) or 0),
            lossless=bool(item.get("lossless", True)),
            method=str(item.get("method", "unknown")),
            note=str(item.get("note", "")),
            quality=item.get("quality"),
            codec=item.get("codec"),
            psnr=item.get("psnr_db"),
        )
        for item in data.get("candidates", [])
    ]
    output = data.get("output")
    return CompressionResult(
        input=Path(str(data.get("input", "?"))),
        original_size=int(data.get("original_size", 0) or 0),
        target=int(data.get("target", 0) or 0),
        mode=str(data.get("mode", "auto")),
        ok=bool(data.get("ok", False)),
        output=Path(str(output)) if output else None,
        final_size=int(data.get("final_size", 0) or 0),
        method=str(data.get("method", "none")),
        lossless=bool(data.get("lossless", True)),
        message=str(data.get("message", "")),
        candidates=candidates,
        errors=[str(error) for error in data.get("errors", [])],
        extra_outputs=[Path(str(item)) for item in data.get("extra_outputs", [])],
        elapsed=float(data.get("elapsed", 0) or 0),
        dry_run=bool(data.get("dry_run", False)),
        cancelled=bool(data.get("cancelled", False)),
    )


def explain_report(path: Path | str) -> str:
    """Explain every result in a JSON report written by ``report.write_json``."""
    report_path = Path(path)
    data = json.loads(report_path.read_text(encoding="utf-8"))
    results = [_result_from_dict(item) for item in data.get("results", [])]
    totals = data.get("summary") or {}
    lines = [
        f"Explanation of report {report_path.name}",
        "-" * 60,
        f"Files: {totals.get('files', len(results))} | "
        f"succeeded: {totals.get('succeeded', sum(1 for r in results if r.ok))} | "
        f"failed: {totals.get('failed', sum(1 for r in results if not r.ok))} | "
        f"saved: {human_size(totals.get('saved_bytes', 0))} "
        f"({totals.get('saved_percent', 0)}%)",
    ]
    if not results:
        lines.append("This report contains no file results.")
    for index, result in enumerate(results, 1):
        lines.extend(["", f"[{index}/{len(results)}]", explain(result)])
    return "\n".join(lines)


def recommend(path: Path | str, *, target: int | None = None) -> str:
    """Recommend compression settings for ``path`` in plain language.

    Runs a read-only analysis and uses available backends/history hints to
    suggest a practical mode and preset.
    """
    file_path = Path(path)
    info = analyze(file_path)
    category = str(info.get("category", "binary"))
    size = int(info.get("size", 0) or 0)
    strategies = info.get("strategies") or []
    lines = [
        f"Recommendations for {file_path.name}",
        "-" * 40,
        f"Type: {category} ({info.get('extension') or 'no extension'}), size {human_size(size)}",
    ]
    if not strategies:
        lines.append("- No specialised strategies apply; the lossless container is the safest choice.")
    if category in {"image", "video", "audio"}:
        lines.append("- Use `auto` for a balanced lossless-then-lossy result when you need to fit a strict limit.")
        lines.append("- Use `lossless` when visual/audio fidelity matters more than size.")
        if category == "image":
            lines.append("- Run `wickompress compare original compressed` (or the GUI Compare view) to inspect quality loss.")
        if category == "video":
            lines.append("- Ensure ffmpeg is available for the best remux/transcode candidates.")
    elif category in {"text", "document", "archive", "binary"}:
        lines.append("- `lossless`/`auto` is recommended: these formats are usually best repacked without data loss.")
    if target and target > 0 and size <= target:
        lines.append(f"- File already fits {human_size(target)}; compression is optional.")
    elif target and target > 0:
        lines.append(f"- Target {human_size(target)} is below the current size; consider `--split` if no single candidate fits.")
        if category in {"image", "video"}:
            lines.append("- `balanced` or `aggressive` mode may be required to meet a tight target.")
    lines.extend([
        "- Use `wickompress benchmark FILE` to compare every candidate before choosing.",
        "- Save a preset (`wickompress presets save ...`) once you find settings you like.",
    ])
    lines.append("")
    lines.append("Analysis details:")
    lines.append(explain_analysis(file_path))
    return "\n".join(lines)


__all__ = ["explain", "explain_analysis", "explain_report", "recommend", "why_not_smaller"]
