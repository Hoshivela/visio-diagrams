"""Private P2 measurements backed by the existing Windows GDI implementation.

This adapter removes the documented legacy rasterization allowances; it never
changes the old measurement/wrapping code or estimates a missing font/glyph.
Sessions own their GDI handles and caches and must not be shared across threads.
"""
from dataclasses import dataclass
from enum import Enum
import math
import platform

from ..errors import GenerationError
from ..text_layout import DPI, TEXT_MARGIN, WindowsFont, source_text, wrap_text

STANDARD_U_GLYPH = "中"
LEGACY_WIDTH_ALLOWANCE = 1.05
LEGACY_HEIGHT_ALLOWANCE = 1.04
MIN_FONT_PT = 8.0


class MeasurementInputError(ValueError):
    def __init__(self, code, path, message):
        self.code, self.path, self.message = code, path, message
        super().__init__(f"{code} at {path}: {message}")


def _positive(value, path):
    if type(value) not in (int, float):
        raise MeasurementInputError("INVALID_MEASUREMENT_INPUT", path, "Expected a positive finite number")
    try:
        valid = math.isfinite(value) and value > 0
    except OverflowError:
        valid = False
    if not valid:
        raise MeasurementInputError("INVALID_MEASUREMENT_INPUT", path, "Expected a positive finite number")


@dataclass(frozen=True)
class FontContext:
    font_family: str
    font_size_pt: float
    bold: bool = False

    def __post_init__(self):
        if (not isinstance(self.font_family, str) or not self.font_family.strip()
                or any(ord(c) < 32 or c == '"' for c in self.font_family)):
            raise MeasurementInputError("INVALID_FONT", "font_family", "Expected an installed Windows family name")
        object.__setattr__(self, "font_family", self.font_family.strip())
        _positive(self.font_size_pt, "font_size_pt")
        pixels = self.font_size_pt * (DPI / 72)
        if not math.isfinite(pixels) or pixels > 2 ** 31 - 1:
            raise MeasurementInputError("FONT_SIZE_UNSUPPORTED", "font_size_pt", "Font size exceeds the Windows GDI integer range")
        if self.font_size_pt < MIN_FONT_PT:
            raise MeasurementInputError("FONT_BELOW_MINIMUM", "font_size_pt", "P2 does not accept fonts below 8 pt")
        if type(self.bold) is not bool:
            raise MeasurementInputError("INVALID_STYLE", "bold", "Expected a boolean")


@dataclass(frozen=True)
class MeasurementSettings:
    avoid_orphans: bool = False

    def __post_init__(self):
        if type(self.avoid_orphans) is not bool:
            raise MeasurementInputError("INVALID_MEASUREMENT_INPUT", "avoid_orphans", "Expected a boolean")


class MeasurementStatus(Enum):
    MEASURED = "measured"
    FONT_MISSING = "font_missing"
    GLYPH_MISSING = "glyph_missing"
    MEASUREMENT_FAILED = "measurement_failed"
    UNSUPPORTED_TEXT = "unsupported_text"
    TOO_WIDE = "too_wide"


@dataclass(frozen=True)
class MeasurementDiagnostic:
    code: str
    message: str
    path: str
    missing_character: str | None = None


@dataclass(frozen=True)
class MeasurementEvidence:
    backend: str
    platform: str
    python_version: str
    dpi: int
    resolved_font_family: str | None
    aliases: tuple[str, ...]
    font_pixel_height: int
    width_allowance_removed: float = LEGACY_WIDTH_ALLOWANCE
    height_allowance_removed: float = LEGACY_HEIGHT_ALLOWANCE
    u_glyph: str = STANDARD_U_GLYPH
    unit: str = "in"


@dataclass(frozen=True)
class TextMeasurement:
    status: MeasurementStatus
    original_text: str
    normalized_text: str
    rendered_text: str | None
    lines: tuple[str, ...]
    width: float | None
    height: float | None
    line_height: float | None
    u_width: float | None
    context: FontContext
    evidence: MeasurementEvidence
    max_content_width: float | None = None
    diagnostic: MeasurementDiagnostic | None = None
    unit: str = "in"

    @property
    def measured(self):
        return self.status is MeasurementStatus.MEASURED


class _RawFontView:
    """Reuse GDI and legacy word wrapping, without its safety/margin policy."""
    def __init__(self, font, settings):
        self.font = font
        self.family = font.family
        self.avoid_orphans = settings.avoid_orphans

    def measure(self, text, points, bold):
        width, height = self.font.measure(text, points, bold)
        return width / LEGACY_WIDTH_ALLOWANCE, height / LEGACY_HEIGHT_ALLOWANCE

    def check_glyphs(self, text, points, bold):
        return self.font.check_glyphs(text, points, bold)


class MeasurementSession:
    """An explicit, bounded-lifetime cache. No cache is retained after close()."""
    def __init__(self, settings=MeasurementSettings()):
        if type(settings) is not MeasurementSettings:
            raise MeasurementInputError("INVALID_MEASUREMENT_INPUT", "settings", "Expected MeasurementSettings")
        self.settings = settings
        self._fonts = {}
        self._cache = {}
        self._closed = False
        self._environment = (platform.platform(), platform.python_version(), DPI)

    def __enter__(self):
        if self._closed:
            raise MeasurementInputError("SESSION_CLOSED", "session", "Create a new measurement session")
        return self

    def close(self):
        if not self._closed:
            for font in self._fonts.values():
                font.__exit__(None, None, None)
            self._fonts.clear()
            self._cache.clear()
            self._closed = True

    def __exit__(self, *_):
        self.close()

    def _font(self, context):
        family = context.font_family
        if family not in self._fonts:
            font = WindowsFont(family)
            font.__enter__()
            self._fonts[family] = font
        return self._fonts[family]

    def _discard_font(self, family):
        # The legacy select() stores a face before validating its family. A failed
        # face must never be reused on a retry that would skip that validation.
        font = self._fonts.pop(family, None)
        self._cache = {key: value for key, value in self._cache.items()
                       if key[0].font_family != family}
        if font is not None:
            font.__exit__(None, None, None)

    def _evidence(self, context, font=None):
        return MeasurementEvidence(
            "Windows GDI / GetTextExtentPoint32W", *self._environment,
            getattr(font, "family", None), tuple(getattr(font, "aliases", ())),
            max(1, round(context.font_size_pt * DPI / 72)))

    def measure(self, text, context, *, max_content_width=None):
        if self._closed:
            raise MeasurementInputError("SESSION_CLOSED", "session", "Create a new measurement session")
        if type(context) is not FontContext:
            raise MeasurementInputError("INVALID_MEASUREMENT_INPUT", "context", "Expected FontContext")
        if not isinstance(text, str):
            raise MeasurementInputError("INVALID_MEASUREMENT_INPUT", "text", "Expected original text")
        if max_content_width is not None:
            _positive(max_content_width, "max_content_width")
        # Complete input/configuration identity; a family-only or text-only cache
        # would mix styles, point sizes, U definitions or wrapping decisions.
        key = (context, text, max_content_width, self.settings, self._environment,
               STANDARD_U_GLYPH, LEGACY_WIDTH_ALLOWANCE, LEGACY_HEIGHT_ALLOWANCE)
        if key in self._cache:
            return self._cache[key]
        font = None
        missing = None
        try:
            font = self._font(context)
            view = _RawFontView(font, self.settings)
            points, bold = context.font_size_pt, context.bold
            missing = view.check_glyphs(STANDARD_U_GLYPH, points, bold)
            if missing:
                raise GenerationError("FONT_GLYPH_MISSING", f"Font {font.family!r} lacks U glyph {missing!r}", "u_glyph")
            u_width = view.measure(STANDARD_U_GLYPH, points, bold)[0]
            missing = view.check_glyphs(text, points, bold)
            if missing:
                raise GenerationError("FONT_GLYPH_MISSING", f"Font {font.family!r} lacks {missing!r} (U+{ord(missing):04X})", "text")
            cap = float("inf") if max_content_width is None else max_content_width + 2 * TEXT_MARGIN
            layout = wrap_text(view, text, points, bold, cap, "text")
            lines = tuple(layout["text"].split("\n"))
            # Reuse measured lines, not the legacy fixed text-frame margins.
            width = max(view.measure(line, points, bold)[0] for line in lines)
            line_height = layout["lineHeight"]
            height = line_height * len(lines)
            if (not all(math.isfinite(v) for v in (u_width, width, height, line_height))
                    or u_width <= 0 or width < 0 or height <= 0 or line_height <= 0):
                raise GenerationError("FONT_MEASUREMENT_FAILED", "GDI returned invalid or nonpositive dimensions", "text")
            result = TextMeasurement(MeasurementStatus.MEASURED, text, source_text(text),
                                     layout["text"], lines, width, height, line_height,
                                     u_width, context, self._evidence(context, font), max_content_width)
        except (GenerationError, OSError, UnicodeError, ValueError, OverflowError) as error:
            issue = error.diagnostic if isinstance(error, GenerationError) else {
                "code": "FONT_MEASUREMENT_FAILED", "message": str(error), "path": "text"}
            code = issue["code"]
            if code in ("FONT_MISSING", "FONT_MEASUREMENT_FAILED", "WINDOWS_REQUIRED", "INVALID_FONT"):
                self._discard_font(context.font_family)
            status = {"FONT_MISSING": MeasurementStatus.FONT_MISSING,
                      "FONT_GLYPH_MISSING": MeasurementStatus.GLYPH_MISSING,
                      "TEXT_TAB_UNSUPPORTED": MeasurementStatus.UNSUPPORTED_TEXT,
                      "TEXT_TOO_WIDE": MeasurementStatus.TOO_WIDE}.get(code, MeasurementStatus.MEASUREMENT_FAILED)
            result = TextMeasurement(status, text, source_text(text), None, (), None, None,
                                     None, None, context, self._evidence(context, font), max_content_width,
                                     MeasurementDiagnostic(code, issue["message"], issue.get("path", "text"), missing))
        # Failure is not cached: installing a font or restoring a backend can be
        # retried without receiving stale failure evidence.
        if result.measured:
            self._cache[key] = result
        return result

    def measure_u(self, context):
        return self.measure(STANDARD_U_GLYPH, context)


def measure_text(text, context, *, max_content_width=None, settings=MeasurementSettings()):
    with MeasurementSession(settings) as session:
        return session.measure(text, context, max_content_width=max_content_width)
