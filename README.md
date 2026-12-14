# WicKompress

**Lossless-first, Discord-ready compression for files, text, images, audio and video.**

Send files on a free Discord account without Nitro and without silently wrecking
quality. As of August 2026 Discord's free upload limit is **20 MB per file**
(Nitro Basic 50 MB, Nitro 1 GB). The default `discord` preset targets **19.5 MB**
so container overhead can never push you over the edge.

## The honest promise

No tool can make *every* file smaller with literally zero data loss — an already
compressed 4K video cannot become 2 MB without throwing information away.
WicKompress therefore follows a strict policy:

1. **Try lossless first.** Re-encode/repack with bit-exact methods, drop container
   overhead, recompress text and binaries into a self-restoring `.wkc` container.
2. **Only then, if needed and allowed, use tuned lossy compression** (WebP/JPEG
   quality ladders, H.264 CRF search, audio bitrate ladders).
3. **Always report exactly what happened** — which method won, whether it was
   lossless, the before/after size, and every candidate that was tried.

WicKompress is designed to be **multi-compatible**: it can analyze, compress, pack,
and split essentially any file type (text, binaries, documents, media, archives,
unknown formats) through format-specific strategies plus a generic lossless
container fallback. Byte-level splitting/joining works for any file, including
text and arbitrary data.

Use `-m lossless` (or the `discord-lossless` preset) if you never want degradation;
the tool will tell you plainly when a file cannot fit.

## Features

- **Smart auto-detect** — extension **and** magic-byte detection. A file named
  `mystery.dat` that is really a PNG is still treated as an image.
- **Lossless container (`.wkc`)** — any file packs bit-for-bit with lzma/bz2/gzip
  and restores exactly with `wickompress unpack`. Includes original filename,
  size and SHA-256.
- **Image optimisation** — PNG recompression, lossless WebP, animated GIF/WebP
  support, tuned quality ladders and downscaling as a last resort (Pillow and/or
  ImageMagick). When available, external optimizers/encoders such as `oxipng`,
  `pngquant`, `jpegoptim`, `cwebp`, `avifenc`, and `gifsicle` are tried as
  additional candidates.
- **Video & audio** — stream-copy remux first, then sample-based CRF estimation,
  adaptive audio bitrate budgeting and resolution fallback (ffmpeg). Media
  inspection prefers `ffprobe` (JSON) when available and falls back to ffmpeg
  banner parsing.
- **Batch & folders** — compress many files, optionally recursing into folders.
- **Chunk splitter** — split anything into Discord-sized parts with a verified
  manifest; rejoin with `wickompress join`.
- **Send-ready preflight** — validate files before Discord upload, prepare readable
  text parts or playable media segments, and write a non-secret `send-ready.json`
  report. Discord sends are blocked with an actionable error when a file exceeds
  the safe no-Nitro target (9.5 MB by default).
- **Webhook uploader** — send results straight to a Discord channel, with 429
  rate-limit handling. Webhook URLs are masked in output.
- **Presets & config** — built-in and custom profiles stored in
  `~/.wickompress/config.json`.
- **20+ platform targets** — Discord, Telegram, WhatsApp, Signal, Slack, Teams,
  X/Twitter, Instagram, Mastodon, LinkedIn, Gmail, Outlook, GitHub, iMessage and
  more, each with a realistic safe target instead of a hard-limit gamble.
  Category-specific limits (image vs video) are respected automatically.
- **Quality compare** — a draggable before/after image slider with PSNR, SSIM,
  zoom controls and an amplified difference-image export.
- **Benchmark lab** — run every applicable codec on one file and rank the results
  by size, losslessness, speed and PSNR. See the winner before committing.
- **More file formats** — PDF compression (`pypdf`), JSON/JSONL/XML/SVG/CSS
  structure-preserving minification, and ZIP recompression with lossless results.
  AVIF is used automatically when Pillow was built with AVIF support.
- **Statistics dashboard** — KPI cards, 14-day activity chart, savings by method
  and files-by-category breakdown, all from the local run history.
- **Output templates** — name outputs with `{stem}`, `{preset}`, `{date}`,
  `{method}`, `{size}` and more; choose `unique`, `overwrite` or `skip` for
  filename conflicts. Templates behave identically in CLI and GUI.
- **Light/dark themes + tray** — switch palette from the header, minimize to the
  system tray (`pystray`) and get desktop notifications when a batch finishes.
  All extras degrade gracefully when optional packages are absent.
- **CLI + GUI** — identical core, two interfaces (`wickompress gui`). The GUI is
  an instrument-panel interface with a sidebar (Compress / Platforms / Benchmark
  / Compare / Stats / Watch / History / Presets), custom-drawn controls,
  drag-and-drop, first-run empty states, animated progress, result filtering,
  keyboard shortcuts, and live status indicators.
- **Watch folder** — drop files into a directory and they are compressed
  automatically once writing has finished (uses `watchdog` when installed for
  efficient event-driven watching, with polling fallback).
- **Share codes** — turn a small file into a paste-able `WKC1:...` text code for
  chat, and restore it on the other side.
- **Run history** — every run is appended to a local JSONL log for auditing.
- **Quality metrics** — lossy image candidates report a PSNR score in dB so you
  can see the real quality cost, not just a quality slider value.
- **Windows integration** — `wickompress install` adds a PATH shim, Start Menu
  and Desktop shortcuts, and a **Send To** entry, all removable with
  `wickompress install --uninstall`.
- **Portable executables** — standalone GUI and CLI `.exe` files with ffmpeg
  included; no Python install needed on the target machine.
- **JSON reports** for scripting and auditing.
- **Office/ZIP repacking** — `.docx`, `.xlsx`, `.pptx`, `.odt`, `.ods`, `.epub`
  recompressed at DEFLATE level 9 with bit-exact contents (and ODF `mimetype`
  handling). `.gz`/`.bz2`/`.xz` streams are decoded and re-encoded losslessly.
- **Parallel, cancellable batches** — `-j N` runs files concurrently, Ctrl+C or
  the GUI **Cancel** button stops remaining work gracefully, and
  `--skip-existing` resumes an interrupted batch.
- **Dry run** — `--dry-run` (or the GUI chip) reports exactly what *would*
  happen without writing a single file.
- **Structured diagnostics** — `--verbose`, `--log-file` and `--diagnostics`
  produce console, text and JSON-lines logs; `wickompress diagnostics` reads
  them back.
- **Plugins** — drop a `*.py` strategy into `~/.wickompress/plugins/` (or set
  `WICKOMPRESS_PLUGINS`) to add formats; `wickompress plugins` reports what was
  discovered. Shell completion via `wickompress completion <shell>`.
- **Preset sharing** — `wickompress presets share NAME` and
  `wickompress presets import CODE` exchange paste-able `WKC-P1:...` codes.
- **More destinations** — `--send`/`send` now support Discord, Slack incoming
  webhooks and Telegram bots (`--dest-kind`, `--chat-id`). Credentials are
  masked everywhere and `config get webhook_url` hides secrets unless
  `--reveal` is passed.
- **Deduplicated archives** — `wickompress archive create` packs many files and
  folders into one ZIP, storing identical payloads once and optionally trying a
  lossless codec per file. `list`, `extract`, `preview`, `update/merge`, `verify`
  and a GUI **Pack** button are included. Archives can be **password-protected**
  (`--password`) using an encrypted WKCSEC1 wrapper (requires `cryptography`).
- **Secure encryption & file sharing** — `wickompress secure encrypt|decrypt|inspect`
  password-protects any file (WKCSEC1/AES-256-GCM). `wickompress upload` shares
  files via hosting providers (e.g. `gofile`, `0x0`, `tmpfiles`, `fileio`) and
  returns share links.
- **Doctor, explain and HTML reports** — `wickompress doctor` checks the machine
  (Python/modules, external tools, writable paths, disk space, webhook env) and
  tells you how to fix what is missing; `wickompress explain FILE` describes
  the decisions in plain language; `--report report.html` produces a self-contained
  visual report. `wickompress info` exposes expanded backend/capability detection
  (including `ffprobe`, `magick`, `7z`, image/video/archive tools, and optional
  Python packages).
- **Speed & scale** — unchanged files skip detection via a small local cache,
  learned codec hints shorten the search, large files are packed through streaming
  compressors in bounded memory, and `--profile` shows per-stage timings.
- **Safety & integrity** — `wickompress inspect FILE` audits ZIP/`.wkc` inputs for
  traversal, symlinks, encryption and zip bombs. Extraction, share-code restore and
  part joining now write atomically and refuse unsafe names or overwrites.
- **Media smarts** — `wickompress media FILE` reports streams, resolution, fps and
  image recommendations; `contact-sheet` builds a labelled thumbnail grid; sidecar
  subtitles are discovered automatically.
- **GUI UX polish** — image preview pane, drag-reorderable queue (also Ctrl+Up/Down),
  per-file retry and folder opening from results, keyboard navigation, hover help,
  a first-run setup wizard, and toolbar actions for archives, inspection, media
  sheets, explanations and HTML reports.
- **Smarter decisions** — `wickompress recommend FILE` suggests settings, and
  explanations now include a plain-language "why not smaller?" analysis.
- **Integrity & archive workflow** — `wickompress verify` checks `.wkc`, archives
  and split manifests; `archive update|preview|verify` lets you merge, inspect and
  validate archives safely.
- **Workflow controls** — pause/resume batches in the GUI, filter history (`--failed`,
  `--ok`, `--preset`, `--contains`) and rerun failed items with `wickompress rerun`
  or the GUI **Rerun failed** action.
- **Plugin SDK** — `wickompress plugins --new NAME` scaffolds a starter strategy,
  `--verbose` shows metadata/settings, and plugins can declare description,
  version, author and settings.

## Install

Python 3.10+ is required. The core works with the standard library alone;
optional packages and external tools unlock the best compression and workflow.

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
```

`requirements.txt` now includes common workflow extras (e.g. `rich`, `tqdm`,
`watchdog`, `psutil`, `cryptography`) in addition to media/GUI/PDF backends.
Some codec/archive Python packages (`zstandard`, `brotli`, `lz4`, `py7zr`) may
require prebuilt wheels or MSVC Build Tools on certain Python/Windows setups
(notably Python 3.15); WicKompress degrades gracefully and continues to use
stdlib codecs (`lzma`, `bz2`, `gzip`, `deflate`) when they are unavailable.

`pyproject.toml` also provides extras: `media`, `gui`, `docs`, `ui`, `watch`,
`archive`, `speed`, `crypto`, `system`, `compress`, `dev`, and `all`.

`imageio-ffmpeg` can provide a bundled ffmpeg binary, so a separate ffmpeg
install is not always required. For the most accurate media inspection and full
video/audio tooling, install **ffmpeg/ffprobe** and add them to PATH (or set
`ffmpeg_path` / `ffprobe_path` in config). ImageMagick (`magick`) and 7-Zip
(`7z`) are auto-detected when present.

Optional external tools that enable extra candidates/diagnostics when on PATH:
`ffmpeg`, `ffprobe`, `magick`, `7z`, `zstd`, `brotli`, `oxipng`, `pngquant`,
`jpegoptim`, `cwebp`, `avifenc`, `cjxl`, `gifsicle`.

Run `wickompress doctor` to see what is installed, what is missing, and how to
enable it. `wickompress info` reports detected backends/capabilities.

### Portable executables (no Python required)

```powershell
.\build_exe.bat
```

This produces `dist\WicKompress-GUI.exe` (double-click for the desktop app) and
`dist\wickompress.exe` (the full CLI with bundled ffmpeg). Both are self-contained.

### Windows integration

```powershell
wickompress install --dry-run     # see exactly what will change
wickompress install               # add PATH shim + shortcuts (prompts first)
wickompress install --uninstall   # remove everything again
```

After installing, open a **new** terminal and `wickompress` works from anywhere.
Right-clicking a file also offers **Compress with WicKompress**.

## CLI usage

```powershell
# Show what is installed and which presets exist
wickompress info

# Inspect a file without changing it
wickompress analyze photo.jpg

# Compress to the free Discord limit (default preset)
wickompress compress photo.jpg video.mp4 -o ./ready --report report.json

# Strictly lossless: never degrade, tell me if it will not fit
wickompress compress document.pdf -p discord-lossless

# Custom target and aggressive mode
wickompress compress big.mkv -t 20MB -m aggressive

# A whole folder tree
wickompress compress ./Folder -r -o ./ready

# Target a different platform (picks its safe limit automatically)
wickompress compress clip.mp4 --platform x-video
wickompress compress photo.png --platform x-image -o ./ready

# Predictable output names and conflict handling
wickompress compress ./Inbox -o ./ready --template "{stem}-{preset}-{date}.{ext}" --conflict unique

# Send the compressed results straight to Discord
wickompress compress ./clips -p discord --send https://discord.com/api/webhooks/ID/TOKEN

# Split an oversized file and rejoin it later
wickompress split huge.zip -t 19MB -o ./parts
wickompress join ./parts/huge.zip.wkmanifest.json -o restored.zip

# Restore a .wkc container bit-for-bit
wickompress unpack ./ready/notes.wkc

# Manage presets and settings
wickompress presets list
wickompress presets save tiny -t 500KB -m lossless --description "small attachments"
wickompress config list
wickompress config set default_preset discord-lossless

# Verify the installed backends actually execute
wickompress selftest

# Auto-compress anything dropped into a folder
wickompress watch ./Inbox -o ./Ready --interval 5

# Review and clear run history
wickompress history -n 20
wickompress history --clear

# Paste-able text code for chat (great for small config/text files)
wickompress share notes.txt --raw
wickompress receive WKC1:eyJ... -o notes.txt

# Explore platform limits, or check one specific file
wickompress platforms
wickompress platforms --check photo.jpg -p discord

# Benchmark every codec on a file before choosing a preset
wickompress benchmark photo.jpg -t 200KB --json bench.json

# Compare two images (PSNR / SSIM) and export an amplified diff
wickompress compare original.png compressed.jpg --diff difference.png --json metrics.json

# Dashboard from local history
wickompress stats --days 14 --json stats.json

# Plan a batch without writing anything, with 4 workers and resume support
wickompress compress ./Inbox -o ./ready --dry-run -j 4 --skip-existing

# See what strategies would run on a file
wickompress plugins
wickompress completion powershell
wickompress diagnostics -n 20

# Share a preset with a teammate
wickompress presets share discord-lossless
wickompress presets import WKC-P1:eyJ... --name team-preset

# Send via Slack or Telegram (credentials recommended via env:VAR)
wickompress send ./ready/*.png --webhook env:SLACK_URL --kind slack
wickompress send ./ready/clip.mp4 --webhook env:TG_TOKEN --kind telegram --chat-id 12345

# Pack a folder into one deduplicated archive, then inspect and extract it
wickompress archive create ./Inbox -o ./inbox.zip -r
wickompress archive list ./inbox.zip
wickompress inspect ./inbox.zip
wickompress archive extract ./inbox.zip -o ./restored

# Check the machine, explain a decision, and write a visual report
wickompress doctor
wickompress explain ./ready/poster.png
wickompress compress ./ready/* --report ./ready/report.html --profile

# Inspect media and build a contact sheet
wickompress media ./ready/poster.png
wickompress contact-sheet ./ready/*.png -o ./ready/sheet.png --cols 4

# Check or prepare Discord-ready files without sending anything
wickompress preflight ./ready/* --checksums
wickompress preflight ./big-video.mov ./long-notes.txt --prepare -o ./discord-ready
wickompress preflight ./discord-ready/* --json

# Verify integrity, get recommendations, and rerun failures
wickompress verify ./inbox.zip ./ready/file.wkc
wickompress recommend ./photos/shot.png -t 10MB
wickompress history --failed --contains shot
wickompress rerun --limit 50 -o ./retry

# Update/preview archives and scaffold a plugin
wickompress archive update ./inbox.zip ./more-files -o ./inbox-v2.zip
wickompress archive preview ./inbox-v2.zip
wickompress plugins --new my_format
wickompress plugins --verbose

# Password-protect archives/files and upload/share
wickompress archive create ./Inbox -o ./inbox.zip --password "env:WKC_ARCHIVE_PW"
wickompress archive extract ./inbox.zip.wkenc -o ./restored --password "env:WKC_ARCHIVE_PW"
wickompress secure encrypt notes.txt --password "env:WKC_FILE_PW"
wickompress secure decrypt notes.txt.wkenc --password "env:WKC_FILE_PW" -o notes.txt
wickompress secure inspect notes.txt.wkenc
wickompress upload ./ready/video.mp4 --provider gofile
wickompress upload ./ready/file.zip --provider catbox
wickompress upload ./ready/temp.txt --provider litterbox --duration 12h
# providers: gofile, 0x0, tmpfiles, fileio, catbox, litterbox
```

Launch the GUI with `wickompress gui`, double-click `run_gui.bat`, or run the
standalone `dist\WicKompress-GUI.exe`. Use the sidebar to jump between Compress,
Platforms, Benchmark lab, Quality compare, Statistics, Watch folder, History and
Presets. The header has a theme toggle, a **Check** button (environment doctor) and
(when `pystray` is installed) a **Hide** button that minimizes to the system tray.
In the GUI: **Ctrl+O** adds files, **Ctrl+Enter** compresses, **Delete** removes a
selected input, **Ctrl+Up/Down** reorders the queue, and **Esc** cancels a run or
clears the selection. Right-click a result for **Retry this file** or **Open output
folder**. Selecting a file shows an image preview; the toolbar adds **Pack**,
**Inspect**, **Sheet** (contact sheet), **Explain** and **HTML** actions.

### Webhook secrets

Pass a URL directly, use `--send @config` (requires `webhook_url` set manually in
the config file), or `--send env:DISCORD_WEBHOOK_URL` (recommended). Webhook
tokens are masked in all output, are never written to JSON reports, and are
**never saved automatically** by the tool.

## Exit codes

`0` success · `1` one or more files failed · `2` bad input/config · `130` cancelled.

## Project layout

```
wickompress/
  core/            pipeline, detector, container, splitter, webhook, config,
                   platforms, naming, compare, benchmark, stats, history,
                   sharecode, watcher, installer, diagnostics, plugins, completion
  core/strategies/ generic / image / audio / video / text / archive / document
                   / office (ZIP containers + single-stream codecs)
  cli.py           argparse CLI (all commands available in the frozen exe)
  gui/app.py       Tkinter instrument-panel UI (8 views, drag-and-drop, themes)
  gui/theme.py     light/dark palettes and custom canvas widgets
  gui/desktop.py   optional system tray + notifications
tests/             unittest round-trip, policy and feature tests
WicKompress.spec / wickompress-cli.spec   PyInstaller build recipes
build_exe.bat      one-command portable build
run_gui.bat / run_cli.bat                 source launchers
```

## License

MIT — built by Wick.
