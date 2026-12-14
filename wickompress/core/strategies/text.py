"""Structure-preserving minification for common text formats."""

from __future__ import annotations

import json
import re
from pathlib import Path

from ..models import Candidate, FileContext
from .base import Strategy

TEXT_EXTENSIONS = {
    "json", "jsonl", "xml", "css", "svg",
    "csv", "yaml", "yml", "html", "htm", "md", "markdown",
}
_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_XML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_BETWEEN_TAGS = re.compile(r">\s+<")
_SPACES = re.compile(r"[ \t]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_TRAILING_SPACE = re.compile(r"[ \t]+$", re.MULTILINE)
_YAML_COMMENT = re.compile(r"(?m)^\s*#.*$")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


class TextStrategy(Strategy):
    name = "Text minifier"
    categories = ("text",)

    def supports(self, ctx: FileContext) -> bool:
        # SVG is detected as an "image" but is really XML text.  Accept it in
        # either category so the minifier is actually reachable.
        if ctx.extension == "svg":
            return True
        return super().supports(ctx) and ctx.extension in TEXT_EXTENSIONS

    def run(
        self,
        ctx: FileContext,
        *,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool = False,
    ) -> list[Candidate]:
        try:
            text = ctx.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            try:
                text = ctx.path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                return []

        ext = ctx.extension
        try:
            if ext == "json":
                minified = json.dumps(json.loads(text), separators=(",", ":"), ensure_ascii=False)
                method, note = "JSON minify", "Whitespace removed; data is unchanged."
            elif ext == "jsonl":
                lines = [json.dumps(json.loads(line), separators=(",", ":"), ensure_ascii=False)
                         for line in text.splitlines() if line.strip()]
                minified = "\n".join(lines)
                method, note = "JSONL minify", "Each record compacted; data is unchanged."
            elif ext in ("xml", "svg"):
                minified = _BETWEEN_TAGS.sub("><", _XML_COMMENT.sub("", text)).strip()
                label = "SVG minify" if ext == "svg" else "XML minify"
                method, note = label, "Inter-tag whitespace and comments removed."
            elif ext == "css":
                minified = _COMMENT.sub("", text)
                minified = _SPACES.sub(" ", minified)
                minified = re.sub(r"\s*([{}:;,>])\s*", r"\1", minified)
                minified = _BLANK_LINES.sub("\n\n", minified).strip()
                method, note = "CSS minify", "Comments and redundant whitespace removed."
            elif ext in ("html", "htm"):
                minified = _HTML_COMMENT.sub("", text)
                minified = _BETWEEN_TAGS.sub("><", minified)
                minified = _BLANK_LINES.sub("\n", minified).strip()
                method, note = "HTML minify", "Comments and inter-tag whitespace removed."
            elif ext in ("yaml", "yml"):
                minified = _YAML_COMMENT.sub("", text)
                minified = _TRAILING_SPACE.sub("", minified)
                minified = _BLANK_LINES.sub("\n\n", minified).strip() + "\n"
                method, note = "YAML minify", "Full-line comments and trailing spaces removed."
            elif ext in ("md", "markdown"):
                minified = _TRAILING_SPACE.sub("", text)
                minified = _BLANK_LINES.sub("\n\n", minified).strip() + "\n"
                method, note = "Markdown minify", "Trailing spaces and excess blank lines removed."
            elif ext == "csv":
                lines = []
                for line in text.splitlines():
                    cells = [cell.strip() for cell in line.split(",")]
                    lines.append(",".join(cells))
                minified = "\n".join(lines).strip() + "\n"
                method, note = "CSV minify", "Whitespace around cells removed; values unchanged."
            else:
                return []
        except (ValueError, TypeError, json.JSONDecodeError):
            return []

        suffix = ".min" + ctx.path.suffix
        out = self.out_path(workdir, ctx.path, suffix, tag="min")
        try:
            out.write_text(minified, encoding="utf-8")
        except OSError:
            return []
        if not out.exists() or out.stat().st_size >= ctx.size:
            out.unlink(missing_ok=True)
            return []
        return [
            self.candidate(
                out,
                lossless=True,
                method=method,
                note=note,
                codec="text",
            )
        ]


__all__ = ["TextStrategy"]
