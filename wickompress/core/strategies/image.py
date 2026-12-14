"""Image compression via Pillow, ImageMagick, and external optimizers.

Lossless candidates (pixel-exact or metadata-only where applicable) come first.
When the file still will not fit and mode permits, visually-tuned lossy
candidates and downscaling are produced. External tools are used opportunistically
when available.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
from pathlib import Path

from ..backends import (
    find_avifenc, find_cwebp, find_gifsicle, find_jpegoptim, find_magick,
    find_oxipng, find_pngquant, has_module,
)
from ..models import Candidate, FileContext
from .base import Strategy

IMAGE_SUFFIXES = {"png", "jpg", "jpeg", "jpe", "gif", "webp", "bmp", "tif", "tiff", "ico"}

# AVIF/HEIC support is optional.  Recent Pillow builds can handle AVIF on their
# own; HEIC/HEIF usually needs pillow-heif.  Register it once at import time and
# only advertise the extra suffixes when a decoder is actually present.
_HEIF_AVAILABLE = False
try:  # optional
    import pillow_heif  # type: ignore

    pillow_heif.register_heif_opener()
    _HEIF_AVAILABLE = True
except Exception:  # pragma: no cover - platform dependent
    pass

try:  # optional - Pillow >= 11 may already ship an AVIF plugin
    from PIL import features as _pil_features  # type: ignore

    if _pil_features.check("avif") or _HEIF_AVAILABLE:
        IMAGE_SUFFIXES |= {"avif", "heic", "heif"}
except Exception:  # pragma: no cover
    if _HEIF_AVAILABLE:
        IMAGE_SUFFIXES |= {"avif", "heic", "heif"}


def _psnr(original, path: Path) -> float | None:
    """Peak signal-to-noise ratio (dB) of an output image vs the original.

    Higher is better; identical pixels report 99 dB.  This gives the report a
    concrete quality number instead of a vague "quality 80" label.
    """
    try:
        from PIL import Image, ImageChops, ImageStat  # type: ignore

        with Image.open(path) as candidate:
            a = original.convert("RGB")
            b = candidate.convert("RGB")
            if a.size != b.size:
                return None
            stat = ImageStat.Stat(ImageChops.difference(a, b))
            mse = sum(value * value for value in stat.rms) / 3
            if mse <= 0:
                return 99.0
            return round(min(99.0, 20 * math.log10(255 / math.sqrt(mse))), 2)
    except Exception:
        return None


def _run_tool(args: list[str], *, timeout: int = 180) -> bool:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
        return result.returncode == 0
    except Exception:
        return False


class ImageStrategy(Strategy):
    name = "Image optimiser"
    categories = ("image",)

    def supports(self, ctx: FileContext) -> bool:
        return super().supports(ctx) and ctx.extension in IMAGE_SUFFIXES

    def run(
        self,
        ctx: FileContext,
        *,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool = False,
    ) -> list[Candidate]:
        candidates: list[Candidate] = []
        # External optimizers can help even without Pillow.
        candidates.extend(self._with_external_tools(ctx, target, mode, workdir, strip_metadata))
        if has_module("PIL"):
            candidates.extend(self._with_pillow(ctx, target, mode, workdir, strip_metadata))
        elif find_magick():
            candidates.extend(self._with_magick(ctx, target, mode, workdir, strip_metadata))
        # Deduplicate by resolved path identity/size+method not necessary; pipeline picks best.
        return candidates

    # ----------------------------------------------------------- external tools
    def _with_external_tools(
        self,
        ctx: FileContext,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool,
    ) -> list[Candidate]:
        ext = ctx.extension.lower()
        candidates: list[Candidate] = []

        def add_copy(src_tool_out: Path, *, lossless: bool, method: str, note: str, codec: str, quality: float | None = None) -> None:
            if src_tool_out.exists() and src_tool_out.stat().st_size > 0:
                candidates.append(self.candidate(
                    src_tool_out, lossless=lossless, method=method, note=note,
                    quality=quality, codec=codec,
                ))

        # PNG: oxipng (lossless), pngquant (lossy palette) if allowed
        if ext == "png":
            oxipng = find_oxipng()
            if oxipng:
                out = self.out_path(workdir, ctx.path, ".png", tag="oxipng")
                try:
                    shutil.copy2(ctx.path, out)
                except OSError:
                    out.unlink(missing_ok=True)
                else:
                    args = [oxipng, "-o", "4", "--strip", "safe" if strip_metadata else "none", str(out)]
                    if _run_tool(args) and out.exists():
                        add_copy(out, lossless=True, method="oxipng", note="Lossless PNG optimization via oxipng.", codec="png")
                    else:
                        out.unlink(missing_ok=True)
            if mode != "lossless":
                pngquant = find_pngquant()
                if pngquant:
                    out = self.out_path(workdir, ctx.path, ".png", tag="pngquant")
                    args = [pngquant, "--force", "--skip-if-larger", "--output", str(out), "--quality=65-95", "256", str(ctx.path)]
                    if _run_tool(args) and out.exists():
                        add_copy(out, lossless=False, method="pngquant", note="Palette-based PNG quantization via pngquant.", codec="png", quality=80.0)
                    else:
                        out.unlink(missing_ok=True)

        # JPEG: jpegoptim strip / recompress
        if ext in {"jpg", "jpeg", "jpe"}:
            jpegoptim = find_jpegoptim()
            if jpegoptim:
                # Lossless-ish metadata/structure optimization copy
                out = self.out_path(workdir, ctx.path, ".jpg", tag="jpegoptim")
                try:
                    shutil.copy2(ctx.path, out)
                except OSError:
                    out.unlink(missing_ok=True)
                else:
                    args = [jpegoptim, "--quiet", "--preserve", str(out)]
                    if strip_metadata:
                        args.insert(2, "--strip-all")
                    if _run_tool(args) and out.exists():
                        add_copy(out, lossless=not strip_metadata, method="jpegoptim",
                                 note="JPEG optimization via jpegoptim" + (" (metadata stripped)." if strip_metadata else "."),
                                 codec="jpeg")
                    else:
                        out.unlink(missing_ok=True)
                if mode != "lossless":
                    for q in (85, 75):
                        outq = self.out_path(workdir, ctx.path, ".jpg", tag=f"jpegoptimq{q}")
                        try:
                            shutil.copy2(ctx.path, outq)
                        except OSError:
                            outq.unlink(missing_ok=True)
                            continue
                        args = [jpegoptim, "--quiet", f"--max={q}", "--all-progressive", str(outq)]
                        if strip_metadata:
                            args.insert(2, "--strip-all")
                        if _run_tool(args) and outq.exists():
                            add_copy(outq, lossless=False, method="jpegoptim (recompress)",
                                     note=f"JPEG recompression via jpegoptim (max quality {q}).", codec="jpeg", quality=float(q))
                        else:
                            outq.unlink(missing_ok=True)

        # GIF: gifsicle
        if ext == "gif":
            gifsicle = find_gifsicle()
            if gifsicle:
                out = self.out_path(workdir, ctx.path, ".gif", tag="gifsicle")
                args = [gifsicle, "-O3", str(ctx.path), "-o", str(out)]
                if _run_tool(args) and out.exists():
                    add_copy(out, lossless=True, method="gifsicle", note="GIF optimization via gifsicle (-O3).", codec="gif")
                else:
                    out.unlink(missing_ok=True)
                if mode != "lossless":
                    for colors in (128, 64):
                        outc = self.out_path(workdir, ctx.path, ".gif", tag=f"gifsicle{colors}")
                        args = [gifsicle, "-O3", f"--colors={colors}", str(ctx.path), "-o", str(outc)]
                        if _run_tool(args) and outc.exists():
                            add_copy(outc, lossless=False, method="gifsicle (palette)",
                                     note=f"GIF palette reduction via gifsicle ({colors} colors).", codec="gif", quality=float(colors))
                        else:
                            outc.unlink(missing_ok=True)

        # Direct encoders to modern formats (useful when Pillow plugins unavailable)
        cwebp = find_cwebp()
        if cwebp and ext not in {"webp"}:
            out = self.out_path(workdir, ctx.path, ".webp", tag="cwebp-lossless")
            args = [cwebp, "-quiet", "-lossless", str(ctx.path), "-o", str(out)]
            if _run_tool(args) and out.exists():
                add_copy(out, lossless=True, method="cwebp (lossless)", note="Lossless WebP via cwebp.", codec="webp-lossless")
            else:
                out.unlink(missing_ok=True)
            if mode != "lossless":
                for q in (85, 75, 65):
                    outq = self.out_path(workdir, ctx.path, ".webp", tag=f"cwebpq{q}")
                    args = [cwebp, "-quiet", "-q", str(q), str(ctx.path), "-o", str(outq)]
                    if _run_tool(args) and outq.exists():
                        add_copy(outq, lossless=False, method="cwebp", note=f"WebP via cwebp (quality {q}).", codec="webp", quality=float(q))
                    else:
                        outq.unlink(missing_ok=True)

        avifenc = find_avifenc()
        if avifenc and mode != "lossless" and ext not in {"avif"}:
            for q in (45, 35):
                out = self.out_path(workdir, ctx.path, ".avif", tag=f"avifenc{q}")
                args = [avifenc, "--min", "0", "--max", "63", "-a", "end-usage=q", "-a", f"cq-level={q}", "-s", "6", str(ctx.path), str(out)]
                if _run_tool(args) and out.exists():
                    add_copy(out, lossless=False, method="avifenc", note=f"AVIF via avifenc (cq-level {q}).", codec="avif", quality=float(max(1, 63 - q)))
                else:
                    out.unlink(missing_ok=True)

        return candidates

    # ------------------------------------------------------------------ Pillow
    def _with_pillow(
        self,
        ctx: FileContext,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool,
    ) -> list[Candidate]:
        from PIL import Image, ImageSequence  # type: ignore

        candidates: list[Candidate] = []
        try:
            with Image.open(ctx.path) as image:
                image.load()
                frames = getattr(image, "n_frames", 1)
                animated = frames > 1
                fmt = (image.format or ctx.extension.lstrip(".")).upper()
                base_mode = "RGBA" if "A" in image.getbands() or animated else "RGB"

                def save(out: Path, out_format: str, **kwargs: object) -> Path | None:
                    try:
                        if animated and out_format in ("WEBP", "GIF"):
                            frame_list = [f.convert(base_mode).copy() for f in ImageSequence.Iterator(image)]
                            frame_list[0].save(
                                out,
                                format=out_format,
                                save_all=True,
                                append_images=frame_list[1:],
                                **kwargs,
                            )
                        else:
                            frame = image.convert(base_mode)
                            frame.save(out, format=out_format, **kwargs)
                        return out if out.exists() and out.stat().st_size > 0 else None
                    except (OSError, ValueError, KeyError):
                        out.unlink(missing_ok=True)
                        return None

                # ---- lossless ------------------------------------------------
                png_path = self.out_path(workdir, ctx.path, ".png", tag="opt")
                if save(png_path, "PNG", optimize=True, compress_level=9):
                    candidates.append(
                        self.candidate(
                            png_path,
                            lossless=True,
                            method="PNG recompression",
                            note="Pixel-exact PNG recompression (level 9).",
                            codec="png",
                        )
                    )

                webp_path = self.out_path(workdir, ctx.path, ".webp", tag="lossless")
                if save(webp_path, "WEBP", lossless=True, quality=100, method=6):
                    candidates.append(
                        self.candidate(
                            webp_path,
                            lossless=True,
                            method="Lossless WebP",
                            note="Pixel-exact WebP; browsers and Discord display it natively.",
                            codec="webp-lossless",
                        )
                    )

                if fmt == "GIF" and animated:
                    gif_path = self.out_path(workdir, ctx.path, ".gif", tag="opt")
                    if save(gif_path, "GIF", optimize=True):
                        candidates.append(
                            self.candidate(
                                gif_path,
                                lossless=True,
                                method="GIF re-optimisation",
                                note="Re-optimised palette, same frames.",
                                codec="gif",
                            )
                        )

                # ---- lossy (only when allowed and still needed) --------------
                if mode == "lossless":
                    return candidates
                has_room = any(c.size <= target for c in candidates)
                if has_room:
                    return candidates

                for quality in (90, 80, 68, 55):
                    out = self.out_path(workdir, ctx.path, ".webp", tag=f"q{quality}")
                    if save(out, "WEBP", quality=quality, method=6):
                        candidates.append(
                            self.candidate(
                                out,
                                lossless=False,
                                method="WebP (tuned)",
                                note=f"WebP quality {quality}.",
                                quality=quality,
                                codec="webp",
                                psnr=_psnr(image, out),
                            )
                        )

                for quality in (92, 82, 70):
                    out = self.out_path(workdir, ctx.path, ".jpg", tag=f"q{quality}")
                    if save(out, "JPEG", quality=quality, optimize=True, subsampling=0 if quality >= 90 else 2):
                        candidates.append(
                            self.candidate(
                                out,
                                lossless=False,
                                method="JPEG (tuned)",
                                note=f"JPEG quality {quality}.",
                                quality=quality,
                                codec="jpeg",
                                psnr=_psnr(image, out),
                            )
                        )

                # AVIF is often 30-50% smaller than WebP at equivalent quality.
                avif_ok = False
                try:
                    from PIL import features  # type: ignore

                    avif_ok = bool(features.check("avif"))
                except Exception:
                    pass
                if avif_ok and not animated:
                    for quality in (60, 45):
                        out = self.out_path(workdir, ctx.path, ".avif", tag=f"avif{quality}")
                        if save(out, "AVIF", quality=quality):
                            candidates.append(
                                self.candidate(
                                    out,
                                    lossless=False,
                                    method="AVIF (tuned)",
                                    note=f"AVIF quality {quality} - usually the smallest visual format.",
                                    quality=quality,
                                    codec="avif",
                                    psnr=_psnr(image, out),
                                )
                            )

                if target and ctx.size and target / ctx.size < 0.3:
                    ladder = ((0.7, 72), (0.5, 68), (0.35, 62), (0.25, 55))
                    for scale, quality in ladder:
                        small = image.convert(base_mode).copy()
                        small.thumbnail(
                            (max(1, int(small.width * scale)), max(1, int(small.height * scale))),
                            Image.Resampling.LANCZOS,
                        )
                        out = self.out_path(workdir, ctx.path, ".webp", tag=f"scale{int(scale*100)}")
                        try:
                            small.save(out, format="WEBP", quality=quality, method=6)
                        except (OSError, ValueError):
                            out.unlink(missing_ok=True)
                            continue
                        if out.exists():
                            candidates.append(
                                self.candidate(
                                    out,
                                    lossless=False,
                                    method="WebP (downscaled)",
                                    note=f"Resized to {small.width}x{small.height} (quality {quality}).",
                                    quality=quality * scale,
                                    codec="webp",
                                )
                            )
                            if out.stat().st_size <= target:
                                break
                        if avif_ok and not animated:
                            avif_out = self.out_path(
                                workdir, ctx.path, ".avif", tag=f"scale{int(scale*100)}avif"
                            )
                            try:
                                small.save(avif_out, format="AVIF", quality=quality - 10)
                            except (OSError, ValueError):
                                avif_out.unlink(missing_ok=True)
                            else:
                                if avif_out.exists():
                                    candidates.append(
                                        self.candidate(
                                            avif_out,
                                            lossless=False,
                                            method="AVIF (downscaled)",
                                            note=f"Resized to {small.width}x{small.height}, AVIF quality {quality - 10}.",
                                            quality=(quality - 10) * scale,
                                            codec="avif",
                                        )
                                    )
            return candidates
        except (OSError, ValueError, SyntaxError):
            return candidates

    # -------------------------------------------------------------- ImageMagick
    def _with_magick(
        self,
        ctx: FileContext,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool,
    ) -> list[Candidate]:
        magick = find_magick()
        if not magick:
            return []
        candidates: list[Candidate] = []

        def run(args: list[str], out: Path, *, lossless: bool, method: str, note: str, codec: str, quality: float | None = None) -> None:
            try:
                result = subprocess.run(
                    [magick, str(ctx.path), *args, str(out)],
                    capture_output=True,
                    timeout=120,
                    check=False,
                )
                if result.returncode == 0 and out.exists() and out.stat().st_size > 0:
                    candidates.append(
                        self.candidate(out, lossless=lossless, method=method, note=note, quality=quality, codec=codec)
                    )
                else:
                    out.unlink(missing_ok=True)
            except (OSError, subprocess.SubprocessError):
                out.unlink(missing_ok=True)

        strip = ["-strip"] if strip_metadata else []
        run(
            [*strip, "-define", "png:compression-level=9"],
            self.out_path(workdir, ctx.path, ".png", tag="magick"),
            lossless=True,
            method="ImageMagick PNG optimise",
            note="Visually lossless PNG optimise via ImageMagick.",
            codec="png",
        )
        run(
            [*strip, "-define", "webp:lossless=true"],
            self.out_path(workdir, ctx.path, ".webp", tag="magick-lossless"),
            lossless=True,
            method="ImageMagick lossless WebP",
            note="Lossless WebP conversion via ImageMagick.",
            codec="webp-lossless",
        )
        if mode != "lossless":
            for quality in (85, 70):
                run(
                    ["-strip", "-quality", str(quality)],
                    self.out_path(workdir, ctx.path, ".webp", tag=f"magickq{quality}"),
                    lossless=False,
                    method="ImageMagick WebP",
                    note=f"WebP quality {quality} via ImageMagick.",
                    quality=quality,
                    codec="webp",
                )
                run(
                    ["-strip", "-quality", str(quality)],
                    self.out_path(workdir, ctx.path, ".jpg", tag=f"magickjq{quality}"),
                    lossless=False,
                    method="ImageMagick JPEG",
                    note=f"JPEG quality {quality} via ImageMagick.",
                    quality=quality,
                    codec="jpeg",
                )
        return candidates

    # ------------------------------------------------------------------ Pillow
    def _with_pillow(
        self,
        ctx: FileContext,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool,
    ) -> list[Candidate]:
        from PIL import Image, ImageSequence  # type: ignore

        candidates: list[Candidate] = []
        try:
            with Image.open(ctx.path) as image:
                image.load()
                frames = getattr(image, "n_frames", 1)
                animated = frames > 1
                fmt = (image.format or ctx.extension.lstrip(".")).upper()
                base_mode = "RGBA" if "A" in image.getbands() or animated else "RGB"

                def save(out: Path, out_format: str, **kwargs: object) -> Path | None:
                    try:
                        if animated and out_format in ("WEBP", "GIF"):
                            frame_list = [f.convert(base_mode).copy() for f in ImageSequence.Iterator(image)]
                            frame_list[0].save(
                                out,
                                format=out_format,
                                save_all=True,
                                append_images=frame_list[1:],
                                **kwargs,
                            )
                        else:
                            frame = image.convert(base_mode)
                            frame.save(out, format=out_format, **kwargs)
                        return out if out.exists() and out.stat().st_size > 0 else None
                    except (OSError, ValueError, KeyError):
                        out.unlink(missing_ok=True)
                        return None

                # ---- lossless ------------------------------------------------
                png_path = self.out_path(workdir, ctx.path, ".png", tag="opt")
                if save(png_path, "PNG", optimize=True, compress_level=9):
                    candidates.append(
                        self.candidate(
                            png_path,
                            lossless=True,
                            method="PNG recompression",
                            note="Pixel-exact PNG recompression (level 9).",
                            codec="png",
                        )
                    )

                webp_path = self.out_path(workdir, ctx.path, ".webp", tag="lossless")
                if save(webp_path, "WEBP", lossless=True, quality=100, method=6):
                    candidates.append(
                        self.candidate(
                            webp_path,
                            lossless=True,
                            method="Lossless WebP",
                            note="Pixel-exact WebP; browsers and Discord display it natively.",
                            codec="webp-lossless",
                        )
                    )

                if fmt == "GIF" and animated:
                    gif_path = self.out_path(workdir, ctx.path, ".gif", tag="opt")
                    if save(gif_path, "GIF", optimize=True):
                        candidates.append(
                            self.candidate(
                                gif_path,
                                lossless=True,
                                method="GIF re-optimisation",
                                note="Re-optimised palette, same frames.",
                                codec="gif",
                            )
                        )

                # ---- lossy (only when allowed and still needed) --------------
                if mode == "lossless":
                    return candidates
                has_room = any(c.size <= target for c in candidates)
                if has_room:
                    return candidates

                for quality in (90, 80, 68, 55):
                    out = self.out_path(workdir, ctx.path, ".webp", tag=f"q{quality}")
                    if save(out, "WEBP", quality=quality, method=6):
                        candidates.append(
                            self.candidate(
                                out,
                                lossless=False,
                                method="WebP (tuned)",
                                note=f"WebP quality {quality}.",
                                quality=quality,
                                codec="webp",
                                psnr=_psnr(image, out),
                            )
                        )

                for quality in (92, 82, 70):
                    out = self.out_path(workdir, ctx.path, ".jpg", tag=f"q{quality}")
                    if save(out, "JPEG", quality=quality, optimize=True, subsampling=0 if quality >= 90 else 2):
                        candidates.append(
                            self.candidate(
                                out,
                                lossless=False,
                                method="JPEG (tuned)",
                                note=f"JPEG quality {quality}.",
                                quality=quality,
                                codec="jpeg",
                                psnr=_psnr(image, out),
                            )
                        )

                # AVIF is often 30-50% smaller than WebP at equivalent quality.
                avif_ok = False
                try:
                    from PIL import features  # type: ignore

                    avif_ok = bool(features.check("avif"))
                except Exception:
                    pass
                if avif_ok and not animated:
                    for quality in (60, 45):
                        out = self.out_path(workdir, ctx.path, ".avif", tag=f"avif{quality}")
                        if save(out, "AVIF", quality=quality):
                            candidates.append(
                                self.candidate(
                                    out,
                                    lossless=False,
                                    method="AVIF (tuned)",
                                    note=f"AVIF quality {quality} - usually the smallest visual format.",
                                    quality=quality,
                                    codec="avif",
                                    psnr=_psnr(image, out),
                                )
                            )

                if target and ctx.size and target / ctx.size < 0.3:
                    ladder = ((0.7, 72), (0.5, 68), (0.35, 62), (0.25, 55))
                    for scale, quality in ladder:
                        small = image.convert(base_mode).copy()
                        small.thumbnail(
                            (max(1, int(small.width * scale)), max(1, int(small.height * scale))),
                            Image.Resampling.LANCZOS,
                        )
                        out = self.out_path(workdir, ctx.path, ".webp", tag=f"scale{int(scale*100)}")
                        try:
                            small.save(out, format="WEBP", quality=quality, method=6)
                        except (OSError, ValueError):
                            out.unlink(missing_ok=True)
                            continue
                        if out.exists():
                            candidates.append(
                                self.candidate(
                                    out,
                                    lossless=False,
                                    method="WebP (downscaled)",
                                    note=f"Resized to {small.width}x{small.height} (quality {quality}).",
                                    quality=quality * scale,
                                    codec="webp",
                                )
                            )
                            if out.stat().st_size <= target:
                                break
                        if avif_ok and not animated:
                            avif_out = self.out_path(
                                workdir, ctx.path, ".avif", tag=f"scale{int(scale*100)}avif"
                            )
                            try:
                                small.save(avif_out, format="AVIF", quality=quality - 10)
                            except (OSError, ValueError):
                                avif_out.unlink(missing_ok=True)
                            else:
                                if avif_out.exists():
                                    candidates.append(
                                        self.candidate(
                                            avif_out,
                                            lossless=False,
                                            method="AVIF (downscaled)",
                                            note=f"Resized to {small.width}x{small.height}, AVIF quality {quality - 10}.",
                                            quality=(quality - 10) * scale,
                                            codec="avif",
                                        )
                                    )
            return candidates
        except (OSError, ValueError, SyntaxError):
            return candidates

    # -------------------------------------------------------------- ImageMagick
    def _with_magick(
        self,
        ctx: FileContext,
        target: int,
        mode: str,
        workdir: Path,
        strip_metadata: bool,
    ) -> list[Candidate]:
        magick = find_magick()
        if not magick:
            return []
        candidates: list[Candidate] = []

        def run(args: list[str], out: Path, *, lossless: bool, method: str, note: str, codec: str, quality: float | None = None) -> None:
            try:
                result = subprocess.run(
                    [magick, str(ctx.path), *args, str(out)],
                    capture_output=True,
                    timeout=120,
                    check=False,
                )
                if result.returncode == 0 and out.exists() and out.stat().st_size > 0:
                    candidates.append(
                        self.candidate(out, lossless=lossless, method=method, note=note, quality=quality, codec=codec)
                    )
                else:
                    out.unlink(missing_ok=True)
            except (OSError, subprocess.SubprocessError):
                out.unlink(missing_ok=True)

        strip = ["-strip"] if strip_metadata else []
        run(
            [*strip, "-define", "png:compression-level=9"],
            self.out_path(workdir, ctx.path, ".png", tag="magick"),
            lossless=True,
            method="ImageMagick PNG optimise",
            note="Visually lossless PNG optimise via ImageMagick.",
            codec="png",
        )
        if mode != "lossless":
            for quality in (85, 70):
                run(
                    ["-strip", "-quality", str(quality)],
                    self.out_path(workdir, ctx.path, ".webp", tag=f"magickq{quality}"),
                    lossless=False,
                    method="ImageMagick WebP",
                    note=f"WebP quality {quality} via ImageMagick.",
                    quality=quality,
                    codec="webp",
                )
        return candidates
