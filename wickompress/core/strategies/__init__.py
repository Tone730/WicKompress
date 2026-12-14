"""Compression strategies, dispatched by detected file category."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import Strategy

if TYPE_CHECKING:  # pragma: no cover
    from ..models import FileContext

from .archive import ArchiveStrategy
from .document import PdfStrategy
from .generic import GenericStrategy
from .image import ImageStrategy
from .media import AudioStrategy, VideoStrategy
from .office import OfficeStrategy, SingleStreamStrategy
from .text import TextStrategy

#: Built-in strategies, most specific first.  The generic lossless container is
#: always last so specialised codecs get the first chance.
STRATEGIES: tuple[Strategy, ...] = (
    ImageStrategy(),
    VideoStrategy(),
    AudioStrategy(),
    PdfStrategy(),
    OfficeStrategy(),
    TextStrategy(),
    SingleStreamStrategy(),
    ArchiveStrategy(),
    GenericStrategy(),
)


def strategies_for(ctx: "FileContext") -> list[Strategy]:
    """Return strategies applicable to a file, most specific first.

    Plugin strategies are appended after the built-ins (but before the generic
    fallback) so a plugin can specialise a format without displacing core
    behaviour.  Discovery is lazy and cached in :mod:`wickompress.core.plugins`.
    """
    from ..plugins import discover  # lazy: avoids an import cycle

    plugins = [s for s in discover() if s.supports(ctx)]
    core = [s for s in STRATEGIES[:-1] if s.supports(ctx)]
    fallback = [s for s in STRATEGIES[-1:] if s.supports(ctx)]
    return core + plugins + fallback


__all__ = ["Strategy", "STRATEGIES", "strategies_for", "OfficeStrategy", "SingleStreamStrategy"]
