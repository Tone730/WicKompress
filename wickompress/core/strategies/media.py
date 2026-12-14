"""Video and audio compression through ffmpeg.

Lossless stream-copy remuxes are tried first.  For lossy work we encode a short
sample to estimate the final size, choose the highest quality (lowest CRF /
highest bitrate) expected to fit the target, then perform one full encode.  A
small fallback ladder handles estimation error.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from ..backends import find_ffmpeg
from ..models import Candidate, FileContext
from ..utils import human_size
from .base import Strategy

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def _run(exe: str, args: list[str], *, timeout: int = 900) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            [exe, "-y", "-hide_banner", "-loglevel", "error", *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return result.returncode == 0, result.stderr[-1500:]
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def _encoders(exe: str) -> set[str]:
    try:
        result = subprocess.run(
            [exe, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
            check=False,
        )
        return {line.split()[1] for line in result.stdout.splitlines() if len(line.split()) >= 2}
    except (OSError, subprocess.SubprocessError):
        return set()


def _duration(exe: str, path: Path) -> float | None:
    try:
        result = subprocess.run(
            [exe, "-hide_banner", "-i", str(path)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=45,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = _DURATION_RE.search(result.stderr)
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


class _MediaStrategy(Strategy):
    kind = "video"
    default_ext = ".mp4"

    def supports(self, ctx: FileContext) -> bool:
        return super().supports(ctx)

    def run(
        self,
        ctx: FileContext,
        *,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool = False,
    ) -> list[Candidate]:
        exe = find_ffmpeg()
        if not exe:
            return []
        candidates: list[Candidate] = []
        candidates.extend(self._lossless(exe, ctx, workdir, strip_metadata))
        if not target or mode == "lossless":
            return candidates
        if ctx.size <= target and candidates:
            return candidates
        candidates.extend(self._lossy(exe, ctx, target, mode, workdir))
        return candidates

    # -------------------------------------------------------------- lossless
    def _lossless(
        self,
        exe: str,
        ctx: FileContext,
        workdir: Path,
        strip_metadata: bool,
    ) -> list[Candidate]:
        # Stream copy is bit-exact for video/audio frames.  Container overhead
        # and metadata are the only things that can shrink.
        ext = self.default_ext
        out = self.out_path(workdir, ctx.path, ext, tag="remux")
        args = ["-i", str(ctx.path), "-map", "0", "-c", "copy"]
        if strip_metadata:
            args += ["-map_metadata", "-1"]
        if ext == ".mp4":
            args += ["-movflags", "+faststart"]
        args.append(str(out))
        ok, _ = _run(exe, args, timeout=max(180, int(ctx.size / 1_000_000 * 2)))
        if not ok or not out.exists():
            out.unlink(missing_ok=True)
            return []
        if out.stat().st_size >= ctx.size:
            out.unlink(missing_ok=True)
            return []
        return [
            self.candidate(
                out,
                lossless=True,
                method="Stream-copy remux",
                note="Bit-exact streams, smaller container/metadata.",
                codec="copy",
            )
        ]

    # ---------------------------------------------------------------- lossy
    def _lossy(
        self,
        exe: str,
        ctx: FileContext,
        target: int,
        mode: str,
        workdir: Path,
    ) -> list[Candidate]:
        raise NotImplementedError


class VideoStrategy(_MediaStrategy):
    name = "Video encoder"
    categories = ("video",)
    kind = "video"
    default_ext = ".mp4"

    def _lossy(
        self,
        exe: str,
        ctx: FileContext,
        target: int,
        mode: str,
        workdir: Path,
    ) -> list[Candidate]:
        encoders = _encoders(exe)
        vcodec = "libx264" if "libx264" in encoders else ("libopenh264" if "libopenh264" in encoders else "mpeg4")
        acodec = "aac" if "aac" in encoders else ("libmp3lame" if "libmp3lame" in encoders else "copy")
        ratio = target / ctx.size if ctx.size else 1.0
        crf = 26 if ratio > 0.6 else 30 if ratio > 0.3 else 34 if ratio > 0.15 else 38
        duration = _duration(exe, ctx.path)

        # Audio eats a fixed number of bytes per second.  On small targets a
        # default 128 kbps track can be *most* of the file, so budget at most
        # ~40% of the target for audio and adapt its bitrate accordingly.
        audio_rate = 128
        if duration and target:
            allowed_kbps = int(target * 8 / duration * 0.4 / 1000)
            audio_rate = max(32, min(128, allowed_kbps or 32))

        # --- estimate with a short sample -----------------------------------
        sample = self.out_path(workdir, ctx.path, ".sample.mp4", tag="probe")
        estimated = None
        for _ in range(3):
            start = max(0.0, (duration or 30) / 2 - 6)
            sample_args = [
                "-ss", f"{start:.2f}", "-t", "12", "-i", str(ctx.path),
                "-map", "0:v:0", "-map", "0:a:0?",
                "-c:v", vcodec, "-preset", "ultrafast",
            ]
            sample_args += self._quality_args(vcodec, crf)
            sample_args += ["-c:a", acodec, "-b:a", f"{min(audio_rate, 96)}k", str(sample)]
            ok, _ = _run(exe, sample_args, timeout=180)
            if ok and sample.exists() and sample.stat().st_size > 0:
                sample_bps = sample.stat().st_size / 12
                estimated = sample_bps * (duration or 60)
                sample.unlink(missing_ok=True)
                if estimated <= target * 0.85:
                    crf = max(18, crf - 3)  # we have room: improve quality
                    continue
                if estimated <= target:
                    break
                crf = min(46, crf + 4)
            else:
                sample.unlink(missing_ok=True)
                break
        sample.unlink(missing_ok=True)

        # --- full encodes, best guess first ---------------------------------
        candidates: list[Candidate] = []
        crfs = [crf]
        if mode == "aggressive":
            crfs = [crf, min(48, crf + 5)]
        elif mode == "auto":
            crfs = [crf, min(46, crf + 4), min(48, crf + 8)]

        preset = "veryfast" if mode == "aggressive" else "fast"
        for current in dict.fromkeys(crfs):
            out = self.out_path(workdir, ctx.path, ".mp4", tag=f"crf{current}")
            args = [
                "-i", str(ctx.path),
                "-map", "0:v:0", "-map", "0:a:0?",
                "-c:v", vcodec, "-preset", preset,
            ]
            args += self._quality_args(vcodec, current)
            args += ["-pix_fmt", "yuv420p", "-c:a", acodec, "-b:a", f"{audio_rate}k", "-movflags", "+faststart", str(out)]
            ok, _ = _run(exe, args, timeout=max(300, int(duration or 60) * 8))
            if ok and out.exists() and out.stat().st_size > 0:
                candidates.append(
                    self.candidate(
                        out,
                        lossless=False,
                        method="H.264/AAC (tuned)",
                        note=f"Video CRF {current}" + (f" (estimated {human_size(int(estimated))})" if estimated else ""),
                        quality=58 - current,  # higher number = better quality
                        codec=vcodec,
                    )
                )
            else:
                out.unlink(missing_ok=True)

        # --- last resort: scale down ----------------------------------------
        if not any(c.size <= target for c in candidates):
            for scale in (0.75, 0.5, 0.35):
                out = self.out_path(workdir, ctx.path, ".mp4", tag=f"scale{int(scale*100)}")
                vf = f"scale=trunc(iw*{scale}/2)*2:trunc(ih*{scale}/2)*2"
                args = [
                    "-i", str(ctx.path), "-map", "0:v:0", "-map", "0:a:0?",
                    "-vf", vf, "-c:v", vcodec, "-preset", "veryfast",
                ]
                args += self._quality_args(vcodec, min(46, crf + 3))
                args += ["-pix_fmt", "yuv420p", "-c:a", acodec, "-b:a", f"{max(32, audio_rate - 16)}k", "-movflags", "+faststart", str(out)]
                ok, _ = _run(exe, args, timeout=max(300, int(duration or 60) * 8))
                if ok and out.exists() and out.stat().st_size > 0:
                    candidates.append(
                        self.candidate(
                            out,
                            lossless=False,
                            method="H.264 (downscaled)",
                            note=f"Resolution x{scale:g}, CRF {min(46, crf + 3)}.",
                            quality=(58 - crf) * scale,
                            codec=vcodec,
                        )
                    )
                else:
                    out.unlink(missing_ok=True)
                if out.exists() and out.stat().st_size <= target:
                    break

        # --- last resort #2: keep video frames, shrink only the audio -------
        if not any(c.size <= target for c in candidates) and candidates and acodec != "copy":
            source = min(candidates, key=lambda c: c.size)
            for rate in (48, 32):
                out = self.out_path(workdir, ctx.path, ".mp4", tag=f"audio{rate}k")
                args = [
                    "-i", str(source.path), "-map", "0:v:0", "-map", "0:a:0?",
                    "-c:v", "copy", "-c:a", acodec, "-b:a", f"{rate}k",
                    "-movflags", "+faststart", str(out),
                ]
                ok, _ = _run(exe, args, timeout=300)
                if ok and out.exists() and out.stat().st_size > 0:
                    candidates.append(
                        self.candidate(
                            out,
                            lossless=False,
                            method="Video untouched / audio reduced",
                            note=f"Video stream copied unchanged; audio lowered to {rate} kbps.",
                            quality=max(1.0, 58 - crf),
                            codec=acodec,
                        )
                    )
                    if out.stat().st_size <= target:
                        break
                else:
                    out.unlink(missing_ok=True)
        return candidates

    @staticmethod
    def _quality_args(vcodec: str, crf: int) -> list[str]:
        if vcodec == "mpeg4":
            return ["-qscale:v", str(max(2, min(31, crf - 18)))]
        return ["-crf", str(crf)]


class AudioStrategy(_MediaStrategy):
    name = "Audio encoder"
    categories = ("audio",)
    kind = "audio"
    default_ext = ".m4a"

    def _lossy(
        self,
        exe: str,
        ctx: FileContext,
        target: int,
        mode: str,
        workdir: Path,
    ) -> list[Candidate]:
        encoders = _encoders(exe)
        if "aac" in encoders:
            codec, ext = "aac", ".m4a"
        elif "libmp3lame" in encoders:
            codec, ext = "libmp3lame", ".mp3"
        elif "libopus" in encoders:
            codec, ext = "libopus", ".ogg"
        else:
            return []

        ratio = target / ctx.size if ctx.size else 1.0
        if ratio > 0.5:
            bitrate = 192
        elif ratio > 0.25:
            bitrate = 128
        elif ratio > 0.12:
            bitrate = 96
        else:
            bitrate = 64
        ladder = [bitrate]
        if mode == "auto":
            ladder += [max(48, bitrate - 48), max(32, bitrate - 96)]
        elif mode == "aggressive":
            ladder += [max(32, bitrate - 96)]

        candidates: list[Candidate] = []
        for rate in dict.fromkeys(ladder):
            out = self.out_path(workdir, ctx.path, ext, tag=f"{rate}k")
            args = ["-i", str(ctx.path), "-map", "0:a:0", "-c:a", codec, "-b:a", f"{rate}k"]
            if codec == "libopus":
                args += ["-vbr", "on"]
            args.append(str(out))
            ok, _ = _run(exe, args, timeout=max(180, int(ctx.size / 100_000)))
            if ok and out.exists() and out.stat().st_size > 0:
                candidates.append(
                    self.candidate(
                        out,
                        lossless=False,
                        method="Audio re-encode",
                        note=f"{codec} at {rate} kbps.",
                        quality=float(rate),
                        codec=codec,
                    )
                )
            else:
                out.unlink(missing_ok=True)
        return candidates
