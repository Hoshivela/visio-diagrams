"""Private P2 initial sizes; sidecars never rewrite P1 content or geometry."""
from dataclasses import dataclass
import math

from .measurement import (FontContext, MeasurementDiagnostic, MeasurementInputError,
                          MeasurementSession, MeasurementStatus, TextMeasurement)
from .model import BasicElement


@dataclass(frozen=True)
class InitialParameters:
    """Initial, adjustable coefficients in U; these are not hard constraints."""
    padding_left_u: float = 1.0
    padding_right_u: float = 1.0
    padding_top_u: float = 0.75
    padding_bottom_u: float = 0.75
    gap_x_u: float = 2.0
    gap_y_u: float = 2.0

    def __post_init__(self):
        for name in self.__dataclass_fields__:
            value = getattr(self, name)
            try:
                valid = type(value) in (int, float) and math.isfinite(value) and value >= 0
            except OverflowError:
                valid = False
            if not valid:
                raise MeasurementInputError("INVALID_INITIAL_PARAMETER", name, "Expected a finite nonnegative coefficient in U")


@dataclass(frozen=True)
class InitialSize:
    element_id: str
    source_text: str
    measurement: TextMeasurement
    width: float | None
    height: float | None
    padding_left: float | None
    padding_right: float | None
    padding_top: float | None
    padding_bottom: float | None
    gap_x: float | None
    gap_y: float | None
    parameters: InitialParameters
    target_content_width: float | None = None
    exception_candidate: bool = False
    diagnostic: MeasurementDiagnostic | None = None
    unit: str = "in"

    @property
    def measured(self):
        return self.measurement.measured


def compute_initial_size(element, measurement, *, parameters=InitialParameters(),
                         target_content_width=None, exception_candidate=False, diagnostic=None):
    """Pure arithmetic on actual measurements; no font, position or Goal work."""
    if type(element) is not BasicElement:
        raise MeasurementInputError("INVALID_SIZE_INPUT", "element", "Expected P1 BasicElement")
    if type(measurement) is not TextMeasurement:
        raise MeasurementInputError("INVALID_SIZE_INPUT", "measurement", "Expected TextMeasurement")
    if measurement.original_text != element.content:
        raise MeasurementInputError("CONTENT_MISMATCH", "measurement.original_text", "Measurement must retain this element's exact original text")
    if type(parameters) is not InitialParameters:
        raise MeasurementInputError("INVALID_SIZE_INPUT", "parameters", "Expected InitialParameters")
    if type(exception_candidate) is not bool:
        raise MeasurementInputError("INVALID_SIZE_INPUT", "exception_candidate", "Expected a boolean")
    if exception_candidate and (type(diagnostic) is not MeasurementDiagnostic
                                or not diagnostic.code.strip() or not diagnostic.message.strip()):
        raise MeasurementInputError("EXCEPTION_REASON_REQUIRED", "diagnostic", "Independent-size exceptions must record a reason")
    if target_content_width is not None:
        try:
            valid_target = (type(target_content_width) in (int, float)
                            and math.isfinite(target_content_width) and target_content_width > 0)
        except OverflowError:
            valid_target = False
        if not valid_target:
            raise MeasurementInputError("INVALID_SIZE_INPUT", "target_content_width", "Expected a finite positive content width")
    if measurement.unit != "in" or measurement.evidence.unit != "in":
        raise MeasurementInputError("UNIT_MISMATCH", "measurement.unit", "P2 sizes use inches explicitly")
    if not measurement.measured:
        return InitialSize(element.id, element.content, measurement, None, None,
                           None, None, None, None, None, None, parameters,
                           target_content_width, False, measurement.diagnostic)
    values = (measurement.u_width, measurement.width, measurement.height, measurement.line_height)
    try:
        finite_dimensions = all(type(v) in (int, float) and math.isfinite(v) for v in values)
    except OverflowError:
        finite_dimensions = False
    if (not finite_dimensions or measurement.u_width <= 0 or measurement.width < 0
            or measurement.height <= 0 or measurement.line_height <= 0):
        raise MeasurementInputError("INVALID_SIZE_INPUT", "measurement", "Expected valid measured dimensions")
    u = measurement.u_width
    left, right = parameters.padding_left_u * u, parameters.padding_right_u * u
    top, bottom = parameters.padding_top_u * u, parameters.padding_bottom_u * u
    width, height = measurement.width + left + right, measurement.height + top + bottom
    gap_x, gap_y = parameters.gap_x_u * u, parameters.gap_y_u * u
    if not all(math.isfinite(v) for v in (width, height, left, right, top, bottom, gap_x, gap_y)):
        raise MeasurementInputError("SIZE_OVERFLOW", "parameters", "Initial size overflowed the finite measurement range")
    return InitialSize(element.id, element.content, measurement, width, height,
                       left, right, top, bottom, gap_x, gap_y, parameters,
                       target_content_width, exception_candidate, diagnostic)


def initial_size(element, context, *, session=None, target_content_width=None,
                 parameters=InitialParameters()):
    """Measure a P1 element, try the caller's content width, and return a sidecar.

    A protected word that cannot fit produces an independent-size *candidate*
    retaining its reason. No geometry is written and no candidate is selected.
    """
    if type(element) is not BasicElement:
        raise MeasurementInputError("INVALID_SIZE_INPUT", "element", "Expected P1 BasicElement")
    if type(context) is not FontContext:
        raise MeasurementInputError("INVALID_SIZE_INPUT", "context", "Expected FontContext")
    if session is None:
        with MeasurementSession() as owned:
            return initial_size(element, context, session=owned,
                                target_content_width=target_content_width, parameters=parameters)
    if type(session) is not MeasurementSession:
        raise MeasurementInputError("INVALID_SIZE_INPUT", "session", "Expected MeasurementSession")
    measured = session.measure(element.content, context, max_content_width=target_content_width)
    exception_candidate = False
    reason = None
    if target_content_width is not None and measured.status is MeasurementStatus.TOO_WIDE:
        reason = measured.diagnostic
        measured = session.measure(element.content, context)
        exception_candidate = measured.measured
    return compute_initial_size(element, measured, parameters=parameters,
                                target_content_width=target_content_width,
                                exception_candidate=exception_candidate, diagnostic=reason)
