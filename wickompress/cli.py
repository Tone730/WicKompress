"""Command-line interface for WicKompress."""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .core import diagnostics
from .core import history as run_history
from .core import installer, plugins, sharecode
from .core.backends import capabilities
from .core.benchmark import benchmark, render_text as render_bench
from .core.compare import compare_images, describe as describe_compare, make_diff_image
from .core.completion import SHELLS, generate as generate_completion
from .core.config import (
    SECRET_KEYS,
    all_presets,
    config_path,
    delete_preset,
    get_preset,
    load_config,
    mask_value,
    masked_config,
    resolve_target,
    save_config,
    save_preset,
)
from .core.container import describe as describe_wkc, unpack_file
from .core.doctor import check as doctor_check, has_failures, render as render_doctor
from .core.explain import explain_analysis, explain_report
from .core.models import MODES
from .core.naming import CONFLICT_POLICIES
from .core.pipeline import analyze, compress_batch
from .core.platforms import all_platforms, check_file, get_platform
from .core.report import render_details, render_profile, render_table, summary, write_json
from .core.report_html import write_html
from .core.stats import compute_stats, render_text as render_stats
from .core.splitter import describe as describe_split, join_parts, split_file
from .core.utils import human_size, parse_size
from .core.webhook import (
    DESTINATION_KINDS,
    WebhookError,
    destination_kind,
    is_webhook_url,
    mask_destination,
    send_to_destination,
)
from .core.watcher import watch as watch_folder


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wickompress",
        description=(
            "Lossless-first, Discord-ready compression for files, text, images, audio and video.\n"
            "Free Discord accounts allow 20 MB per file; the default 'discord' preset targets 19.5 MB."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"WicKompress {__version__}")
    parser.add_argument("--config", metavar="PATH", help="Use an alternate config file")
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose diagnostic logging")
    parser.add_argument("--log-file", metavar="PATH", help="Write a text log to this file")
    parser.add_argument("--diagnostics", metavar="PATH", nargs="?", const=True,
                        help="Write JSON-lines diagnostics (default: ~/.wickompress/diagnostics.jsonl)")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    # ---- compress -----------------------------------------------------
    comp = sub.add_parser("compress", aliases=["c"], help="Compress files or folders")
    comp.add_argument("inputs", nargs="+", metavar="PATH", help="Files and/or folders")
    comp.add_argument("-t", "--target", help="Target size, e.g. 20MB, 19MiB, 500KB")
    comp.add_argument("-p", "--preset", help="Preset name (default: discord)")
    comp.add_argument("--platform", metavar="KEY",
                      help="Target platform (e.g. telegram, x-video, gmail) - sets the preset")
    comp.add_argument("-m", "--mode", choices=MODES, help="Quality policy (default: from preset)")
    comp.add_argument("-o", "--out", metavar="DIR", help="Output directory")
    comp.add_argument("--template", metavar="TEXT",
                      help="Output filename template, e.g. '{stem}-{preset}-{date}.{ext}'")
    comp.add_argument("--conflict", choices=CONFLICT_POLICIES,
                      help="What to do when an output filename exists (default: unique)")
    comp.add_argument("--report", metavar="FILE", help="Write a report (.json or .html)")
    comp.add_argument("--profile", action="store_true",
                      help="Print a per-stage timing breakdown")
    comp.add_argument("--split", action="store_true", default=None,
                      help="Split into Discord-sized chunks if needed")
    comp.add_argument("--strip-metadata", action="store_true", default=None,
                      help="Remove embedded metadata")
    comp.add_argument("-r", "--recursive", action="store_true", help="Recurse into folders")
    comp.add_argument("-j", "--jobs", type=int, default=None,
                      help="Parallel worker threads (default: 1; use 2-8 for big batches)")
    comp.add_argument("--skip-existing", "--resume", action="store_true",
                      help="Skip files whose output already exists")
    comp.add_argument("--dry-run", action="store_true",
                      help="Plan only: report what would happen, write nothing")
    comp.add_argument("--send", metavar="DEST",
                      help="Send results to a destination (URL, @config, or env:NAME)")
    comp.add_argument("--dest-kind", choices=DESTINATION_KINDS, default=None,
                      help="Destination type for --send (default: auto-detect / config)")
    comp.add_argument("--chat-id", help="Telegram chat ID (required for telegram)")
    comp.add_argument("--content", help="Message text for the destination")
    comp.add_argument("--username", help="Override destination username")
    comp.add_argument("-q", "--quiet", action="store_true", help="Only print errors")
    comp.add_argument("--no-history", action="store_true", help="Do not record this run in history")

    # ---- analyze ------------------------------------------------------
    ana = sub.add_parser("analyze", aliases=["a"], help="Detect file types without changing anything")
    ana.add_argument("inputs", nargs="+", metavar="PATH")

    # ---- inspect ------------------------------------------------------
    insp = sub.add_parser("inspect", help="Inspect a ZIP or .wkc for safety risks")
    insp.add_argument("file", metavar="FILE", help="File to inspect (.zip or .wkc)")

    # ---- archive ------------------------------------------------------
    arc = sub.add_parser("archive", help="Build/list/extract/verify a deduplicated archive")
    arc_sub = arc.add_subparsers(dest="archive_command")
    arc_create = arc_sub.add_parser("create", aliases=["pack"], help="Create an archive")
    arc_create.add_argument("inputs", nargs="+", metavar="PATH")
    arc_create.add_argument("-o", "--out", metavar="FILE", help="Output archive (.wkcarchive.zip)")
    arc_create.add_argument("-n", "--name", default="archive",
                            help="Archive name stored in the manifest")
    arc_create.add_argument("--no-dedupe", action="store_true",
                            help="Store identical files separately")
    arc_create.add_argument("--no-optimize", action="store_true",
                            help="Store raw bytes instead of trying lossless codecs")
    arc_create.add_argument("-r", "--recursive", action="store_true",
                            help="Recurse into folders")
    arc_create.add_argument("--codec", default="auto",
                            choices=("auto", "lzma", "bz2", "gzip", "deflate", "stored"),
                            help="Preferred inner codec (default: auto)")
    arc_create.add_argument("--password", help="Encrypt the archive (WKCSEC1, requires cryptography). Use env:VAR to read from environment.")
    arc_list = arc_sub.add_parser("list", aliases=["ls"], help="List an archive")
    arc_list.add_argument("archive", help="Path to the archive")
    arc_list.add_argument("--password", help="Password for encrypted archives (or env:VAR)")
    arc_extract = arc_sub.add_parser("extract", aliases=["x"], help="Extract an archive")
    arc_extract.add_argument("archive", help="Path to the archive")
    arc_extract.add_argument("-o", "--out", metavar="DIR", required=True,
                             help="Destination folder")
    arc_extract.add_argument("--force", action="store_true", help="Overwrite existing files")
    arc_extract.add_argument("--dry-run", action="store_true",
                             help="Preview what would be restored, without writing files")
    arc_extract.add_argument("--password", help="Password for encrypted archives (or env:VAR)")
    arc_update = arc_sub.add_parser("update", aliases=["merge"], help="Add files to an existing archive")
    arc_update.add_argument("archive", help="Existing archive to update")
    arc_update.add_argument("inputs", nargs="+", metavar="PATH", help="Files/folders to add")
    arc_update.add_argument("-o", "--out", metavar="FILE", help="Output archive (default: <name>.updated...)")
    arc_update.add_argument("--no-dedupe", action="store_true", help="Store identical files separately")
    arc_update.add_argument("--no-optimize", action="store_true", help="Store raw bytes")
    arc_update.add_argument("-r", "--recursive", action="store_true", help="Recurse into folders")
    arc_update.add_argument("--codec", default="auto",
                            choices=("auto", "lzma", "bz2", "gzip", "deflate", "stored"))
    arc_update.add_argument("--password", help="Password for the source archive (or env:VAR)")
    arc_update.add_argument("--out-password", help="Password for the output archive; defaults to source password when updating encrypted archives (or env:VAR)")
    arc_preview = arc_sub.add_parser("preview", help="Show what extraction would restore")
    arc_preview.add_argument("archive", help="Path to the archive")
    arc_preview.add_argument("-o", "--out", metavar="DIR", help="Preview destinations under this directory")
    arc_preview.add_argument("--password", help="Password for encrypted archives (or env:VAR)")
    arc_verify = arc_sub.add_parser("verify", help="Verify every payload in an archive")
    arc_verify.add_argument("archive", help="Path to the archive")
    arc_verify.add_argument("--password", help="Password for encrypted archives (or env:VAR)")

    # ---- split / join -------------------------------------------------
    spl = sub.add_parser("split", help="Split a file into Discord-sized parts")
    spl.add_argument("file")
    spl.add_argument("-t", "--chunk-size", default="19MB", help="Max part size (default: 19MB)")
    spl.add_argument("-o", "--out", metavar="DIR")

    join = sub.add_parser("join", help="Rejoin parts using a .wkmanifest.json")
    join.add_argument("manifest")
    join.add_argument("-o", "--out", metavar="FILE")
    join.add_argument("--no-verify", action="store_true", help="Skip hash verification")

    # ---- unpack -------------------------------------------------------
    unpack = sub.add_parser("unpack", aliases=["decompress", "u"],
                            help="Restore a .wkc file bit-for-bit")
    unpack.add_argument("files", nargs="+")
    unpack.add_argument("-o", "--out", metavar="DIR")
    unpack.add_argument("--force", action="store_true", help="Overwrite existing files")

    # ---- send ---------------------------------------------------------
    snd = sub.add_parser("send", help="Send files to Discord, Slack or Telegram")
    snd.add_argument("files", nargs="+")
    snd.add_argument("--webhook", required=True, help="Webhook URL/token, @config, or env:NAME")
    snd.add_argument("--kind", choices=DESTINATION_KINDS, default=None,
                     help="Destination type (default: auto-detect)")
    snd.add_argument("--chat-id", help="Telegram chat ID")
    snd.add_argument("--content")
    snd.add_argument("--username")

    # ---- presets ------------------------------------------------------
    pres = sub.add_parser("presets", help="Manage saved presets")
    pres_sub = pres.add_subparsers(dest="preset_command")
    pres_sub.add_parser("list", aliases=["ls"])
    save = pres_sub.add_parser("save", aliases=["add"])
    save.add_argument("name")
    save.add_argument("-t", "--target", required=True)
    save.add_argument("-m", "--mode", default="auto", choices=MODES)
    save.add_argument("--description", default="")
    save.add_argument("--strip-metadata", action="store_true")
    save.add_argument("--split", action="store_true")
    dele = pres_sub.add_parser("delete", aliases=["rm"])
    dele.add_argument("name")
    shrp = pres_sub.add_parser("share", help="Encode a preset as a paste-able code")
    shrp.add_argument("name")
    imp = pres_sub.add_parser("import", help="Import a preset from a share code")
    imp.add_argument("code")
    imp.add_argument("--name", help="Override the imported preset name")

    # ---- watch --------------------------------------------------------
    wat = sub.add_parser("watch", help="Auto-compress files dropped into a folder")
    wat.add_argument("paths", nargs="+", metavar="DIR", help="Folders to watch")
    wat.add_argument("-t", "--target", help="Target size (default: preset)")
    wat.add_argument("-p", "--preset", help="Preset name (default: discord)")
    wat.add_argument("-m", "--mode", choices=MODES)
    wat.add_argument("-o", "--out", metavar="DIR")
    wat.add_argument("--interval", type=float, default=5.0, help="Poll interval in seconds (default: 5)")
    wat.add_argument("--no-recursive", action="store_true", help="Do not descend into subfolders")
    wat.add_argument("--strip-metadata", action="store_true")
    wat.add_argument("--split", action="store_true")
    wat.add_argument("--delete-original", action="store_true",
                     help="Remove source after successful compression")

    # ---- history / config ---------------------------------------------
    his = sub.add_parser("history", help="Show past runs")
    his.add_argument("-n", "--limit", type=int, default=20)
    his.add_argument("--clear", action="store_true")
    his.add_argument("--failed", action="store_true", help="Show only failed or cancelled runs")
    his.add_argument("--ok", action="store_true", help="Show only successful runs")
    his.add_argument("--cancelled", action="store_true", help="Show only cancelled runs")
    his.add_argument("--preset", help="Filter by preset name")
    his.add_argument("--contains", help="Filter by input filename/path substring")

    rerun = sub.add_parser("rerun", help="Recompress failed files from history or a report")
    rerun.add_argument("--report", metavar="FILE", help="JSON report to read failures from")
    rerun.add_argument("-n", "--limit", type=int, default=100, help="History entries to scan (default: 100)")
    rerun.add_argument("-p", "--preset", help="Preset to use (default: configured default)")
    rerun.add_argument("-m", "--mode", choices=MODES, help="Quality policy override")
    rerun.add_argument("-t", "--target", help="Target size override")
    rerun.add_argument("-o", "--out", metavar="DIR", help="Output directory")
    rerun.add_argument("-j", "--jobs", type=int, default=None, help="Parallel workers")
    rerun.add_argument("--dry-run", action="store_true", help="Plan only")

    cfg = sub.add_parser("config", help="Read or change default settings")
    cfg.add_argument("action", choices=("list", "get", "set"), nargs="?", default="list")
    cfg.add_argument("key", nargs="?")
    cfg.add_argument("value", nargs="?")
    cfg.add_argument("--reveal", action="store_true",
                     help="Show secret values verbatim (default: masked)")

    # ---- share codes ---------------------------------------------------
    shr = sub.add_parser("share", help="Encode a file as paste-able text")
    shr.add_argument("file")
    shr.add_argument("--raw", action="store_true", help="Print only the code (no markdown fence)")

    recv = sub.add_parser("receive", help="Restore a file from a share code")
    recv.add_argument("code", nargs="+", help="The WKC1:... code (may be pasted in parts)")
    recv.add_argument("-o", "--out", metavar="FILE")

    # ---- install -------------------------------------------------------
    ins = sub.add_parser("install", help="Install CLI + shortcuts (Windows)")
    ins.add_argument("--yes", action="store_true", help="Skip confirmation")
    ins.add_argument("--dry-run", action="store_true", help="Show the plan only")
    ins.add_argument("--uninstall", action="store_true", help="Remove integration instead")

    # ---- platforms ----------------------------------------------------
    plat = sub.add_parser("platforms", aliases=["platform"],
                          help="List upload limits or check a file against one")
    plat.add_argument("-p", "--platform", metavar="KEY",
                      help="Platform key for --check (default: configured platform)")
    plat.add_argument("--check", metavar="FILE", help="Check whether a file fits a platform")

    # ---- benchmark / compare / stats ----------------------------------
    bench = sub.add_parser("benchmark", aliases=["bench"],
                           help="Run every applicable codec and rank the results")
    bench.add_argument("file")
    bench.add_argument("-t", "--target", help="Target size (default: preset)")
    bench.add_argument("-p", "--preset", help="Preset name (default: discord)")
    bench.add_argument("-m", "--mode", choices=MODES, default="auto")
    bench.add_argument("--progress", action="store_true", help="Print strategy progress")
    bench.add_argument("--json", metavar="FILE", help="Write the full report as JSON")

    cmpr = sub.add_parser("compare", help="Compare two images (PSNR / SSIM)")
    cmpr.add_argument("original")
    cmpr.add_argument("candidate")
    cmpr.add_argument("--diff", metavar="FILE", help="Save an amplified difference image")
    cmpr.add_argument("--json", metavar="FILE", help="Write metrics as JSON")

    stats_cmd = sub.add_parser("stats", help="Show insights from run history")
    stats_cmd.add_argument("-n", "--limit", type=int, default=100_000)
    stats_cmd.add_argument("--days", type=int, default=14, help="Days shown in the trend (default: 14)")
    stats_cmd.add_argument("--json", metavar="FILE", help="Write statistics as JSON")

    # ---- plugins / completion / diagnostics ----------------------------
    plug = sub.add_parser("plugins", help="List, scaffold, or manage strategy plugins")
    plug.add_argument("--verbose", action="store_true", help="Show plugin metadata and settings")
    plug.add_argument("--new", metavar="NAME", help="Create a starter plugin in the plugin directory")
    plug.add_argument("--force", action="store_true", help="Overwrite when used with --new")
    comp_cmd = sub.add_parser("completion", help="Print a shell completion script")
    comp_cmd.add_argument("shell", choices=SHELLS + ("pwsh",))
    diag_cmd = sub.add_parser("diagnostics", help="Show recent diagnostic events")
    diag_cmd.add_argument("-n", "--limit", type=int, default=50)

    # ---- secure / upload ----------------------------------------------
    sec = sub.add_parser("secure", help="Encrypt or decrypt files with a password")
    sec_sub = sec.add_subparsers(dest="secure_command")
    sec_enc = sec_sub.add_parser("encrypt", aliases=["enc", "lock"], help="Encrypt a file (WKCSEC1)")
    sec_enc.add_argument("file", help="File to encrypt")
    sec_enc.add_argument("-o", "--out", metavar="FILE", help="Output file (default: <file>.wkenc)")
    sec_enc.add_argument("--password", required=True, help="Password (or env:VAR)")
    sec_enc.add_argument("--force", action="store_true", help="Overwrite output")
    sec_dec = sec_sub.add_parser("decrypt", aliases=["dec", "unlock"], help="Decrypt a WKCSEC1 file")
    sec_dec.add_argument("file", help="Encrypted file to decrypt")
    sec_dec.add_argument("-o", "--out", metavar="FILE", help="Output file")
    sec_dec.add_argument("--password", required=True, help="Password (or env:VAR)")
    sec_dec.add_argument("--force", action="store_true", help="Overwrite output")
    sec_info = sec_sub.add_parser("inspect", aliases=["info"], help="Show encrypted file metadata")
    sec_info.add_argument("file", help="File to inspect")

    upl = sub.add_parser("upload", aliases=["share-upload"], help="Upload files to a file-sharing host (e.g. Gofile)")
    upl.add_argument("files", nargs="+", metavar="PATH", help="Files to upload")
    upl.add_argument("-p", "--provider", default="gofile",
                     help="Provider: gofile, 0x0, tmpfiles, fileio, catbox, litterbox (default: gofile)")
    upl.add_argument("--timeout", type=int, default=180, help="Network timeout in seconds (default: 180)")
    upl.add_argument("--duration", default="24h",
                     help="Temporary duration for litterbox: 1h, 12h, 24h, 72h (default: 24h)")
    upl.add_argument("--json", action="store_true", help="Print raw result as JSON")

    # ---- send-ready preflight -------------------------------------------
    pre = sub.add_parser(
        "preflight",
        help="Check or prepare files for Discord without sending anything",
    )
    pre.add_argument("files", nargs="+", metavar="PATH")
    pre.add_argument("--target", default="9.5MB", help="Safe target size (default: 9.5MB)")
    pre.add_argument("--prepare", action="store_true",
                     help="Split supported oversized text/media into usable parts")
    pre.add_argument("--no-media-split", action="store_true",
                     help="Do not create playable media segments")
    pre.add_argument("-o", "--out", default="send-ready", metavar="DIR",
                     help="Output directory for prepared parts and manifest")
    pre.add_argument("--checksums", action="store_true", help="Include SHA-256 checksums")
    pre.add_argument("--json", action="store_true", help="Print the result as JSON")

    # ---- verify / recommend --------------------------------------------
    ver = sub.add_parser("verify", help="Verify integrity of .wkc, archives, split manifests, or files")
    ver.add_argument("files", nargs="+", metavar="PATH", help="Files to verify")
    ver.add_argument("--sha256", help="Expected SHA-256 (only valid with a single file)")
    ver.add_argument("--write-manifest", metavar="FILE", help="Write a checksum manifest for the inputs")
    ver.add_argument("--password", help="Password for encrypted archives/files (or env:VAR)")
    rec = sub.add_parser("recommend", help="Suggest compression settings for a file")
    rec.add_argument("file", metavar="FILE")
    rec.add_argument("-t", "--target", help="Target size to consider")

    # ---- doctor / explain ---------------------------------------------
    sub.add_parser("doctor", help="Check the environment and report what needs fixing")
    exp = sub.add_parser("explain", help="Explain a file's analysis or a saved JSON report")
    exp.add_argument("file", metavar="FILE", help="File to analyse when --json is not given")
    exp.add_argument("--json", metavar="REPORT",
                     help="Explain every result in a saved JSON report instead")

    # ---- media --------------------------------------------------------
    media = sub.add_parser("media", help="Inspect image/video/audio metadata")
    media.add_argument("file", metavar="FILE", help="Media file to inspect")
    sheet = sub.add_parser("contact-sheet", help="Build a labelled thumbnail grid")
    sheet.add_argument("files", nargs="+", metavar="FILES", help="Images to include")
    sheet.add_argument("-o", "--out", required=True, metavar="OUT",
                       help="Output PNG path")
    sheet.add_argument("--cols", type=int, default=4, help="Columns (default: 4)")
    sheet.add_argument("--thumb", type=int, default=160,
                       help="Thumbnail size in px (default: 160)")

    # ---- selftest -----------------------------------------------------
    sub.add_parser("selftest", help="Verify bundled backends actually execute")

    # ---- info / gui ---------------------------------------------------
    sub.add_parser("info", help="Show detected backends and configuration")
    sub.add_parser("gui", help="Launch the desktop interface")

    return parser


def _resolve_webhook(value: str | None, config: dict) -> str | None:
    if not value:
        return None
    if value == "@config":
        url = (config.get("webhook_url") or config.get("last_webhook_url")
               or config.get("webhook_token") or config.get("telegram_token") or "")
        if not url:
            raise ValueError("No destination saved in config. Use `wickompress info` to see the config path.")
        return url
    if value.startswith("env:"):
        name = value[4:]
        url = os.environ.get(name, "")
        if not url:
            raise ValueError(f"Environment variable {name} is not set")
        return url
    return value


def _resolve_secret(value: str | None) -> str | None:
    """Resolve a secret/password argument, supporting ``env:VAR`` indirection."""
    if value is None:
        return None
    text = str(value)
    if text.startswith("env:"):
        name = text[4:].strip()
        resolved = os.environ.get(name, "")
        if not resolved:
            raise ValueError(f"Environment variable {name} is not set")
        return resolved
    return text


def _send_results(
    results,
    webhook_value: str,
    config: dict,
    *,
    content: str | None,
    username: str | None,
    kind: str | None = None,
    chat_id: str | None = None,
) -> None:
    target = _resolve_webhook(webhook_value, config)
    if not target:
        raise ValueError("No destination specified")
    kind = (kind or config.get("destination_kind") or destination_kind(target)).lower()
    if kind not in DESTINATION_KINDS:
        raise ValueError(f"Unknown destination kind {kind!r}")
    files: list[Path] = []
    for result in results:
        if not result.ok:
            continue
        for path in [result.output, *result.extra_outputs]:
            if path and path.is_file() and not path.name.endswith(".wkmanifest.json"):
                files.append(path)
    if not files:
        print("Nothing to send.")
        return
    if kind == "discord":
        from .core.send_ready import validate_files

        preflight = validate_files(files)
        if not preflight.ok:
            details = "; ".join(preflight.problems)
            raise ValueError(
                f"Discord preflight failed: {details}. "
                "Run `wickompress preflight --prepare ...` first."
            )
        files = preflight.files
    print(f"Sending {len(files)} file(s) to {mask_destination(target)} [{kind}] ...")
    if kind == "discord":
        for start in range(0, len(files), 10):
            batch = files[start: start + 10]
            response = send_to_destination(kind, target, batch,
                                           content=content, username=username, chat_id=chat_id)
            print(f"  Sent batch {start // 10 + 1}: message {response.get('id', 'ok')}")
    else:
        response = send_to_destination(kind, target, files,
                                       content=content, username=username, chat_id=chat_id)
        print(f"  Sent: {response.get('id', response.get('ok', 'ok'))}")
    # Deliberately do not persist the destination URL/token - it is a secret.


def _print_strategy_errors(results) -> None:
    warnings = [(r.input.name, err) for r in results for err in r.errors]
    if not warnings:
        return
    print("\nStrategy warnings:")
    for name, message in warnings:
        print(f"  {name}: {message}")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.config:
        os.environ["WICKOMPRESS_CONFIG"] = args.config
    config = load_config()

    diagnostics.configure(
        verbose=args.verbose or bool(config.get("verbose")),
        log_file=args.log_file or config.get("log_file"),
        diagnostics=args.diagnostics or config.get("diagnostics"),
    )

    if not args.command:
        parser.print_help()
        return 0

    try:
        if args.command in ("compress", "c"):
            platform = None
            if args.platform:
                platform = get_platform(args.platform)
                if platform is None:
                    raise ValueError(
                        f"Unknown platform {args.platform!r}; run `wickompress platforms` to list them"
                    )
            preset_name = args.preset or (platform.key if platform else
                                          config.get("default_preset", "discord"))
            preset = get_preset(preset_name, config)
            if preset is None:
                raise ValueError(f"Unknown preset: {preset_name}")
            target = resolve_target(target=args.target, preset=preset.name, config=config)
            if platform and not args.target:
                target = platform.target
            mode = args.mode or (preset.mode if preset.mode in MODES else "auto")
            strip = args.strip_metadata if args.strip_metadata is not None else preset.strip_metadata
            split = args.split if args.split is not None else preset.split
            jobs = args.jobs if args.jobs is not None else int(config.get("jobs", 1) or 1)
            dry_run = args.dry_run or bool(config.get("dry_run", False))
            kind = args.dest_kind or config.get("destination_kind")

            if dry_run and not args.quiet:
                print("DRY RUN - no files will be written.\n")

            def progress(index: int, total: int, file: Path) -> None:
                if not args.quiet:
                    print(f"[{index}/{total}] {file.name}", flush=True)

            stop = threading.Event()
            previous_sigint = None
            try:  # Ctrl+C cancels gracefully instead of killing the process
                previous_sigint = signal.signal(signal.SIGINT, lambda *_: stop.set())
            except (ValueError, AttributeError):  # pragma: no cover - non-main thread
                pass
            try:
                results = compress_batch(
                    args.inputs,
                    target=target,
                    mode=mode,
                    out_dir=args.out,
                    strip_metadata=strip,
                    split=split,
                    recursive=args.recursive,
                    template=args.template if args.template is not None else config.get("output_template") or None,
                    conflict=args.conflict or config.get("conflict_policy", "unique"),
                    preset=preset.name,
                    jobs=jobs,
                    stop_event=stop,
                    skip_existing=args.skip_existing,
                    dry_run=dry_run,
                    progress=progress,
                )
            finally:
                if previous_sigint is not None:  # pragma: no cover - restore
                    signal.signal(signal.SIGINT, previous_sigint)

            if not args.quiet:
                print()
                print(render_table(results))
                _print_strategy_errors(results)
                totals = summary(results)
                cancelled = sum(1 for r in results if r.cancelled)
                suffix = f" | {cancelled} cancelled" if cancelled else ""
                print(
                    f"\n{totals['succeeded']}/{totals['files']} succeeded | "
                    f"{totals['lossless']} lossless | saved {human_size(totals['saved_bytes'])} "
                    f"({totals['saved_percent']}%){suffix}"
                )
            else:
                for result in results:
                    if not result.ok:
                        detail = f" ({'; '.join(result.errors)})" if result.errors else ""
                        print(f"FAIL {result.input}: {result.message}{detail}", file=sys.stderr)
            if args.profile and not args.quiet:
                print("\nTiming profile:")
                print(render_profile(results))
            if args.report:
                report_path = Path(args.report)
                if report_path.suffix.lower() == ".html":
                    path = write_html(results, report_path, target=target)
                else:
                    path = write_json(results, report_path)
                if not args.quiet:
                    print(f"Report: {path}")
            if args.send and not dry_run:
                _send_results(results, args.send, config, content=args.content,
                              username=args.username, kind=kind, chat_id=args.chat_id)
            if not args.no_history and not dry_run:
                try:
                    run_history.append_run(results, target=target, mode=mode, preset=preset.name)
                except OSError:
                    pass  # history is a convenience, never a failure condition
            return 0 if all(r.ok for r in results) else 1

        if args.command in ("analyze", "a"):
            for raw in args.inputs:
                try:
                    info = analyze(Path(raw))
                except FileNotFoundError:
                    print(f"Not found: {raw}")
                    continue
                print(info["description"])
                print(f"  strategies : {', '.join(info['strategies']) or 'none'}")
                print(f"  ffmpeg     : {info['backends']['ffmpeg'] or 'unavailable'}")
                print(f"  image      : {'ready' if info['backends']['image_ready'] else 'unavailable'}")
            return 0

        if args.command == "inspect":
            from .core.safety import assess_wkc, assess_zip

            path = Path(args.file)
            if not path.is_file():
                raise FileNotFoundError(str(path))
            suffix = path.suffix.lower()
            if suffix == ".zip":
                assessment = assess_zip(path)
            elif suffix == ".wkc":
                assessment = assess_wkc(path)
            else:
                print(f"{path.name}: no inspector for this file type "
                      "(supported: .zip, .wkc); no risks assessed")
                return 0
            print(
                f"{path.name}: {assessment.kind} | {assessment.entries} entries | "
                f"{human_size(assessment.size)} on disk | "
                f"{human_size(assessment.uncompressed)} uncompressed | "
                f"max ratio {assessment.ratio:.1f}:1"
            )
            if assessment.risks:
                print("Risks:")
                for risk in assessment.risks:
                    print(f"  - {risk}")
            print(f"Verdict: {'SAFE' if assessment.safe else 'UNSAFE'}")
            return 0 if assessment.safe else 1

        if args.command == "archive":
            from .core.archive import (
                build_archive, describe_archive, extract_archive, list_archive,
                preview_archive, update_archive,
            )

            command = args.archive_command
            password = _resolve_secret(getattr(args, "password", None))
            if command in ("create", "pack"):
                result = build_archive(
                    args.inputs, out=args.out, name=args.name,
                    dedupe=not args.no_dedupe, optimize=not args.no_optimize,
                    recursive=args.recursive, codec=args.codec, password=password,
                )
                print(describe_archive(result.path, password=password))
                return 0
            if command in ("list", "ls"):
                manifest = list_archive(args.archive, password=password)
                print(describe_archive(args.archive, password=password))
                for entry in manifest["entries"]:
                    print(f"  {entry['name'][:40]:40} "
                          f"{human_size(entry['size']):>10}  {entry['method']}")
                return 0
            if command in ("extract", "x"):
                if args.dry_run:
                    for item in preview_archive(args.archive, base=args.out, password=password):
                        print(f"  would restore: {item['destination']}  "
                              f"{human_size(item['size'])}  {item['method']}")
                    return 0
                written = extract_archive(args.archive, args.out, overwrite=args.force, password=password)
                print(f"Extracted {len(written)} file(s) -> {args.out}")
                return 0
            if command == "preview":
                for item in preview_archive(args.archive, base=args.out, password=password):
                    print(f"  {item['destination']}  {human_size(item['size'])}  {item['sha256'][:12]}  {item['method']}")
                return 0
            if command in ("update", "merge"):
                result = update_archive(
                    args.archive, args.inputs, out=args.out,
                    dedupe=not args.no_dedupe, optimize=not args.no_optimize,
                    recursive=args.recursive, codec=args.codec,
                    password=password,
                    out_password=_resolve_secret(getattr(args, "out_password", None)),
                )
                print(describe_archive(result.path, password=_resolve_secret(getattr(args, "out_password", None)) or password))
                return 0
            if command == "verify":
                from .core.verify import render_result, verify_archive

                result = verify_archive(args.archive, password=password)
                print(render_result(result))
                return 0 if result.ok else 1
            parser.print_help()
            return 2

        if args.command == "split":
            result = split_file(args.file, chunk_size=args.chunk_size, out_dir=args.out)
            print(describe_split(result))
            return 0

        if args.command == "join":
            output = join_parts(args.manifest, out_path=args.out, verify=not args.no_verify)
            print(f"Rejoined -> {output} ({human_size(output.stat().st_size)})")
            return 0

        if args.command in ("unpack", "decompress", "u"):
            for raw in args.files:
                output = unpack_file(raw, out_dir=args.out, overwrite=args.force)
                print(f"Restored -> {output}")
            return 0

        if args.command == "send":
            _send_results_from_files(
                args.files, args.webhook, config, args.content, args.username,
                kind=args.kind or config.get("destination_kind"), chat_id=args.chat_id,
            )
            return 0

        if args.command == "presets":
            return _presets_command(args, config)

        if args.command == "watch":
            preset = get_preset(args.preset or config.get("default_preset", "discord"), config)
            if preset is None:
                raise ValueError(f"Unknown preset: {args.preset}")
            target = resolve_target(target=args.target, preset=preset.name, config=config)
            mode = args.mode or preset.mode
            stop = threading.Event()
            print(f"Watching {', '.join(args.paths)} (target {human_size(target)}, {mode}). Ctrl+C to stop.")
            try:
                processed = watch_folder(
                    args.paths,
                    target=target,
                    mode=mode,
                    out_dir=args.out,
                    interval=max(0.5, args.interval),
                    recursive=not args.no_recursive,
                    strip_metadata=args.strip_metadata or preset.strip_metadata,
                    split=args.split or preset.split,
                    delete_original=args.delete_original,
                    stop_event=stop,
                    on_event=lambda event, message: print(f"[{event}] {message}", flush=True),
                )
            except KeyboardInterrupt:
                stop.set()
                processed = 0
            print(f"Done. Processed {processed} file(s).")
            return 0

        if args.command == "history":
            if args.clear:
                run_history.clear_history()
                print("History cleared.")
                return 0
            status = None
            if args.failed:
                status = "failed"
            elif args.ok:
                status = "ok"
            elif args.cancelled:
                status = "cancelled"
            entries = run_history.load_history(
                args.limit, status=status, preset=args.preset, contains=args.contains,
            )
            if not entries:
                print("No matching runs recorded.")
                return 0
            for entry in entries:
                state = "CANCEL" if entry.get("cancelled") else ("OK" if entry.get("ok") else "FAIL")
                name = Path(entry.get("input", "?")).name
                print(
                    f"{run_history.format_time(entry.get('timestamp', 0))}  {state:6}  "
                    f"{name[:32]:32}  {human_size(entry.get('final_size', 0)):>10}  "
                    f"{entry.get('method', '')[:22]}"
                )
            return 0

        if args.command == "rerun":
            inputs: list[Path] = []
            if args.report:
                data = json.loads(Path(args.report).read_text(encoding="utf-8"))
                for item in data.get("results", []):
                    if item.get("ok") and not item.get("cancelled"):
                        continue
                    path = Path(str(item.get("input", "")))
                    if path.is_file():
                        inputs.append(path)
            else:
                inputs = run_history.failed_inputs(limit=args.limit)
            # De-duplicate while preserving order.
            seen: set[str] = set()
            unique: list[Path] = []
            for path in inputs:
                key = str(path).lower()
                if key in seen:
                    continue
                seen.add(key)
                unique.append(path)
            inputs = unique
            if not inputs:
                print("No failed inputs found to rerun.")
                return 0
            print(f"Rerunning {len(inputs)} file(s)...")
            preset_name = args.preset or config.get("default_preset", "discord")
            preset = get_preset(preset_name, config)
            if preset is None:
                raise ValueError(f"Unknown preset: {preset_name}")
            target = resolve_target(target=args.target, preset=preset.name, config=config)
            mode = args.mode or preset.mode
            jobs = args.jobs if args.jobs is not None else int(config.get("jobs", 1) or 1)
            results = compress_batch(
                inputs, target=target, mode=mode, out_dir=args.out,
                jobs=jobs, dry_run=args.dry_run,
                progress=lambda i, t, f: print(f"[{i}/{t}] {f.name}", flush=True),
            )
            print()
            print(render_table(results))
            totals = summary(results)
            print(f"\n{totals['succeeded']}/{totals['files']} succeeded | saved {human_size(totals['saved_bytes'])}")
            return 0 if all(r.ok for r in results) else 1

        if args.command == "config":
            if args.action == "list":
                for key, value in sorted(masked_config(config).items()):
                    print(f"{key} = {value}")
            elif args.action == "get":
                if not args.key:
                    raise ValueError("config get needs a key")
                value = str(config.get(args.key, ""))
                if args.key in SECRET_KEYS and not args.reveal:
                    value = mask_value(args.key, value)
                print(value)
            else:
                if not args.key or args.value is None:
                    raise ValueError("config set needs a key and a value")
                if args.key in SECRET_KEYS and not args.value.startswith(("env:", "@")):
                    print("Note: secrets in config.json are stored as plain text; "
                          "prefer `env:NAME` indirection.", file=sys.stderr)
                config[args.key] = args.value
                save_config(config)
                print(f"Set {args.key}.")
            return 0

        if args.command == "share":
            code = sharecode.encode_file(args.file)
            if args.raw:
                print(code)
            else:
                print(sharecode.describe_code(code))
                print(sharecode.wrap_for_chat(code))
            return 0

        if args.command == "receive":
            output = sharecode.save_code("".join(args.code), out_path=args.out)
            print(f"Restored -> {output}")
            return 0

        if args.command == "install":
            report = (
                installer.uninstall(yes=args.yes, dry_run=args.dry_run)
                if args.uninstall
                else installer.install(yes=args.yes, dry_run=args.dry_run)
            )
            if report.get("cancelled"):
                print("Cancelled; nothing changed.")
                return 1
            if args.dry_run:
                print("Planned changes:")
                for action in report["actions"]:
                    print(f"  - {action}")
            else:
                verb = "Removed" if args.uninstall else "Installed"
                print(f"{verb} WicKompress integration ({', '.join(report.get('done', []))}).")
                if not args.uninstall:
                    print("Open a NEW terminal for the 'wickompress' command to be available.")
            return 0

        if args.command in ("platforms", "platform"):
            platforms = all_platforms()
            if args.check:
                key = args.platform or config.get("default_platform", "discord")
                platform = get_platform(key)
                if platform is None:
                    raise ValueError(f"Unknown platform {key!r}")
                ok, message = check_file(args.check, platform)
                print(("PASS - " if ok else "CHECK - ") + message)
                return 0 if ok else 1
            for platform in sorted(platforms.values(), key=lambda p: (p.group, p.label)):
                print(
                    f"{platform.key:18} {platform.label:28} "
                    f"limit {human_size(platform.limit):>9}  "
                    f"safe {human_size(platform.target):>9}  [{platform.group}]"
                )
                print(f"{'':18} {platform.note}")
            return 0

        if args.command in ("benchmark", "bench"):
            preset = get_preset(args.preset or config.get("default_preset", "discord"), config)
            if preset is None:
                raise ValueError(f"Unknown preset: {args.preset}")
            target = resolve_target(target=args.target, preset=preset.name, config=config)

            def bench_progress(index: int, total: int, name: str) -> None:
                if args.progress:
                    print(f"[{index}/{total}] {name}", flush=True)

            report = benchmark(
                Path(args.file), target=target, mode=args.mode,
                strip_metadata=preset.strip_metadata, progress=bench_progress,
            )
            print(render_bench(report))
            if args.json:
                path = Path(args.json)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(report.as_dict(), indent=2, ensure_ascii=False) + "\n",
                                encoding="utf-8")
                print(f"Report: {path}")
            return 0

        if args.command == "compare":
            result = compare_images(args.original, args.candidate)
            print(describe_compare(result))
            if args.diff:
                make_diff_image(result.original, result.candidate, Path(args.diff))
                print(f"Difference image: {args.diff}")
            if args.json:
                path = Path(args.json)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(result.as_dict(), indent=2, ensure_ascii=False) + "\n",
                                encoding="utf-8")
                print(f"Metrics: {path}")
            return 0

        if args.command == "stats":
            stats = compute_stats(run_history.load_history(args.limit), days=max(1, args.days))
            print(render_stats(stats))
            if args.json:
                path = Path(args.json)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(asdict(stats), indent=2, ensure_ascii=False) + "\n",
                                encoding="utf-8")
                print(f"Statistics: {path}")
            return 0

        if args.command == "plugins":
            if args.new:
                path = plugins.scaffold_plugin(args.new, force=args.force)
                plugins.clear_cache()
                print(f"Created plugin template: {path}")
                print("Edit it, then run `wickompress plugins` to confirm it loads.")
                return 0
            plugins.clear_cache()
            print(plugins.render_report(verbose=args.verbose))
            return 0

        if args.command == "completion":
            print(generate_completion(args.shell, parser), end="")
            return 0

        if args.command == "diagnostics":
            events = diagnostics.read_diagnostics(limit=args.limit)
            if not events:
                print("No diagnostics recorded. Run with --diagnostics or --verbose.")
                return 0
            for entry in events:
                print(json.dumps(entry, ensure_ascii=False))
            return 0

        if args.command == "doctor":
            checks = doctor_check()
            print(render_doctor(checks))
            return 1 if has_failures(checks) else 0

        if args.command == "explain":
            if args.json:
                print(explain_report(args.json))
            else:
                print(explain_analysis(Path(args.file)))
            return 0

        if args.command == "media":
            from .core.media_info import image_report, probe, render as render_media

            path = Path(args.file)
            info = probe(path)
            print(render_media(info))
            if info.kind == "image":
                print("\nImage analysis:")
                report = image_report(path)
                if "error" in report:
                    print(f"  {report['error']}")
                else:
                    print(f"  Format    : {report.get('format')}")
                    print(f"  Mode      : {report.get('mode')}  "
                          f"{report.get('width')}x{report.get('height')}")
                    print(f"  Alpha     : {'yes' if report.get('alpha') else 'no'}")
                    print(f"  Colors    : ~{report.get('distinct_colors')}")
                    print(f"  Metadata  : {report.get('metadata_entries')} entries "
                          f"({report.get('exif_entries')} EXIF)")
                    print("  Suggestions:")
                    for tip in report.get("recommendations", []):
                        print(f"    - {tip}")
            return 0

        if args.command == "contact-sheet":
            from .core.media_info import contact_sheet as make_sheet

            out = make_sheet(args.files, Path(args.out),
                             cols=args.cols, thumb=args.thumb)
            print(f"Contact sheet: {out}")
            return 0

        if args.command == "secure":
            from .core.secure import decrypt_file, encrypt_file, inspect_encrypted

            command = args.secure_command
            if command in ("encrypt", "enc", "lock"):
                password = _resolve_secret(args.password)
                if not password:
                    raise ValueError("A password is required for encryption")
                out = encrypt_file(args.file, password, out_path=args.out, overwrite=args.force)
                print(f"Encrypted -> {out}")
                return 0
            if command in ("decrypt", "dec", "unlock"):
                password = _resolve_secret(args.password)
                if not password:
                    raise ValueError("A password is required for decryption")
                out = decrypt_file(args.file, password, out_path=args.out, overwrite=args.force)
                print(f"Decrypted -> {out}")
                return 0
            if command in ("inspect", "info"):
                info = inspect_encrypted(args.file)
                if not info.encrypted:
                    msg = "Not a WicKompress encrypted (WKCSEC1) file"
                    if info.error:
                        msg += f" ({info.error})"
                    print(msg)
                    return 1
                print(f"Encrypted: yes ({info.format})")
                print(f"  iterations: {info.iterations}")
                print(f"  salt: {info.salt_len} bytes, nonce: {info.nonce_len} bytes")
                return 0
            parser.print_help()
            return 2

        if args.command in ("upload", "share-upload"):
            from .core.sharing import upload as upload_files

            paths = [Path(p) for p in args.files]
            for path in paths:
                if not path.is_file():
                    raise FileNotFoundError(str(path))
            result = upload_files(paths, provider=args.provider, timeout=args.timeout, duration=args.duration)
            if args.json:
                print(json.dumps(result.as_dict(), indent=2, ensure_ascii=False))
            else:
                status = "OK" if result.ok else "FAIL"
                print(f"{status}  provider={result.provider}")
                if result.message:
                    print(f"  {result.message}")
                if result.url:
                    print(f"  link: {result.url}")
                for item in result.files:
                    if item.get("file") and item.get("url") and item.get("url") != result.url:
                        print(f"  - {item['file']}: {item['url']}")
                    elif item.get("direct") and item.get("direct") != result.url:
                        print(f"  - {item['file']} (direct): {item['direct']}")
            return 0 if result.ok else 1

        if args.command == "preflight":
            from .core.send_ready import prepare_for_discord, validate_files

            target = parse_size(args.target)
            if args.prepare:
                result = prepare_for_discord(
                    args.files,
                    out_dir=args.out,
                    target_bytes=target,
                    split_media=not args.no_media_split,
                )
            else:
                result = validate_files(
                    args.files,
                    target_bytes=target,
                    require_checksums=args.checksums,
                )
            if args.json:
                print(json.dumps({
                    "ok": result.ok,
                    "files": [str(path) for path in result.files],
                    "reports": [report.as_dict() for report in result.reports],
                    "problems": result.problems,
                    "manifest": str(result.manifest) if result.manifest else "",
                }, indent=2, ensure_ascii=False))
            else:
                for report in result.reports:
                    state = "READY" if report.fits else "TOO LARGE"
                    print(f"{state:9} {report.final_bytes:>12} bytes  {report.source}")
                    for part in report.parts[1:]:
                        print(f"           part: {part}")
                for problem in result.problems:
                    print(f"ERROR: {problem}")
                if result.manifest:
                    print(f"Manifest: {result.manifest}")
            return 0 if result.ok else 1

        if args.command == "verify":
            from .core.verify import render_result, verify_auto, write_checksum_manifest

            if args.write_manifest:
                path = write_checksum_manifest(args.files, args.write_manifest)
                print(f"Wrote checksum manifest: {path}")
            if args.sha256 and len(args.files) != 1:
                raise ValueError("--sha256 requires exactly one file")
            ok = True
            password = _resolve_secret(getattr(args, "password", None))
            for raw in args.files:
                result = verify_auto(raw, expected_sha256=args.sha256, password=password)
                print(render_result(result))
                if not result.ok:
                    ok = False
            return 0 if ok else 1

        if args.command == "recommend":
            from .core.explain import recommend

            target = parse_size(args.target) if args.target else None
            print(recommend(args.file, target=target))
            return 0

        if args.command == "selftest":
            import subprocess
            import tempfile

            from .core.backends import find_ffmpeg

            ok = True
            exe = find_ffmpeg()
            print(f"ffmpeg path : {exe or 'NOT FOUND'}")
            if exe:
                st = Path(exe).stat()
                print(f"  file       : size={st.st_size} bytes")
                try:
                    version = subprocess.run(
                        [exe, "-version"], capture_output=True, text=True,
                        errors="replace", timeout=30,
                    )
                    print(f"  -version   : rc={version.returncode} "
                          f"{(version.stdout or version.stderr).splitlines()[0][:90]}")
                    if version.returncode != 0:
                        ok = False
                except Exception as exc:
                    ok = False
                    print(f"  -version   : EXCEPTION {type(exc).__name__}: {exc}")
                with tempfile.TemporaryDirectory() as tmp:
                    out = Path(tmp) / "t.mp4"
                    try:
                        enc = subprocess.run(
                            [exe, "-y", "-hide_banner", "-loglevel", "error",
                             "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10",
                             "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                             str(out)],
                            capture_output=True, text=True, errors="replace", timeout=60,
                        )
                        print(f"  x264 encode: rc={enc.returncode} "
                              f"out={out.stat().st_size if out.exists() else 0} "
                              f"stderr={enc.stderr.strip()[:200]}")
                        if enc.returncode != 0 or not out.exists():
                            ok = False
                    except Exception as exc:
                        ok = False
                        print(f"  x264 encode: EXCEPTION {type(exc).__name__}: {exc}")
            else:
                ok = False
            try:
                from PIL import Image  # noqa: F401

                print("Pillow      : OK")
            except Exception as exc:
                ok = False
                print(f"Pillow      : FAIL {exc}")
            print(f"SELFTEST {'PASSED' if ok else 'FAILED'}")
            return 0 if ok else 1

        if args.command == "info":
            caps = capabilities()
            print(f"WicKompress {__version__}")
            print(f"Config     : {config_path()}")
            print(f"ffmpeg     : {caps['ffmpeg'] or 'NOT FOUND (video/audio compression unavailable)'}")
            print(f"Magick     : {caps['magick'] or 'not found (Pillow used for images)'}")
            print(f"Pillow     : {'yes' if caps['pillow'] else 'no'}")
            print(f"GUI        : {'yes' if caps['tkinter'] else 'no'}")
            print(f"Installed  : {'yes' if installer.is_installed() else 'no - run `wickompress install` to add shortcuts'}")
            print(f"History    : {run_history.history_path()}")
            print(f"Plugins    : {plugins.plugin_dir()}")
            print("\nPresets:")
            for name, preset in all_presets(config).items():
                mark = "built-in" if preset.builtin else "saved"
                print(f"  {name:20} {human_size(preset.target):>10}  "
                      f"{preset.mode:10} [{mark}] {preset.description}")
            return 0

        if args.command == "gui":
            from .gui.app import launch

            launch()
            return 0

        parser.print_help()
        return 0

    except (ValueError, FileNotFoundError, WebhookError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130


def _send_results_from_files(files, webhook, config, content, username,
                             kind=None, chat_id=None) -> None:
    from .core.models import CompressionResult

    fake = []
    for raw in files:
        path = Path(raw)
        if not path.is_file():
            raise FileNotFoundError(str(path))
        fake.append(
            CompressionResult(
                input=path,
                original_size=path.stat().st_size,
                target=0,
                mode="auto",
                ok=True,
                output=path,
                final_size=path.stat().st_size,
                method="direct",
            )
        )
    _send_results(fake, webhook, config, content=content, username=username,
                  kind=kind, chat_id=chat_id)


def _presets_command(args: argparse.Namespace, config: dict) -> int:
    command = args.preset_command or "list"
    if command in ("list", "ls"):
        for name, preset in all_presets(config).items():
            mark = "built-in" if preset.builtin else "saved"
            print(f"{name:20} {human_size(preset.target):>10}  "
                  f"{preset.mode:10} [{mark}] {preset.description}")
        return 0
    if command in ("save", "add"):
        save_preset(
            args.name,
            target=args.target,
            mode=args.mode,
            description=args.description,
            strip_metadata=args.strip_metadata,
            split=args.split,
            config=config,
        )
        print(f"Saved preset '{args.name}'.")
        return 0
    if command in ("delete", "rm"):
        delete_preset(args.name, config)
        print(f"Deleted preset '{args.name}' (if it existed).")
        return 0
    if command == "share":
        preset = get_preset(args.name, config)
        if preset is None:
            raise ValueError(f"Unknown preset: {args.name}")
        print(sharecode.encode_preset(preset))
        return 0
    if command == "import":
        imported = sharecode.preset_from_code(args.code)
        name = args.name or imported.name
        save_preset(
            name,
            target=imported.target,
            mode=imported.mode,
            description=imported.description,
            strip_metadata=imported.strip_metadata,
            split=imported.split,
            config=config,
        )
        print(f"Imported preset '{name}'.")
        return 0
    print("Unknown preset command.")
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
