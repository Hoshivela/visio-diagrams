"""P2 size statistics with caller-supplied area references; no rearrangement."""
from dataclasses import dataclass
from collections.abc import Mapping

from .model import ModelError, finite, identifier
from .size_groups import SizeMinimum


@dataclass(frozen=True)
class AreaReference:
    """An explicitly chosen reference, not an inferred neighborhood statistic."""
    area: float
    description: str
    unit: str = "in^2"

    def __post_init__(self):
        if not finite(self.area) or self.area <= 0:
            raise ModelError("INVALID_AREA_REFERENCE", "outliers", "area", "Reference area must be finite and positive")
        if not isinstance(self.description, str) or not self.description.strip():
            raise ModelError("REFERENCE_SOURCE_REQUIRED", "outliers", "description", "Describe who chose the reference and how")
        if self.unit != "in^2":
            raise ModelError("UNIT_MISMATCH", "outliers", "unit", "Area references use square inches")


@dataclass(frozen=True)
class OutlierObservation:
    element_id: str
    width: float
    height: float
    area: float
    reference: AreaReference | None
    area_ratio: float | None
    threshold: float
    is_candidate: bool | None
    code: str
    unit: str = "in^2"


def diagnose_outliers(sizes, *, references=None, threshold=1.5):
    """Return ordered observations without choosing a default reference algorithm.

    With no explicit reference, the ratio and candidate state remain unknown.
    The caller may supply different, explained references for different elements.
    No neighbors, median, maximum, scaling, text editing or grid removal is inferred.
    """
    if not isinstance(sizes, Mapping):
        raise ModelError("INVALID_TYPE", "outliers", "sizes", "Expected an ordered ID-to-SizeMinimum mapping")
    if not finite(threshold) or threshold <= 0:
        raise ModelError("INVALID_THRESHOLD", "outliers", "threshold", "Expected a finite positive ratio")
    references = {} if references is None else references
    if not isinstance(references, Mapping):
        raise ModelError("INVALID_TYPE", "outliers", "references", "Expected explicit ID-to-AreaReference mapping")
    unknown = set(references) - set(sizes)
    if unknown:
        raise ModelError("UNKNOWN_ELEMENT", "outliers", "references", "References must name supplied size observations")
    result = []
    for element_id, size in sizes.items():
        identifier(element_id, "outliers", "sizes")
        if type(size) is not SizeMinimum:
            raise ModelError("INVALID_TYPE", element_id, "size", "Expected SizeMinimum")
        if size.unit != "in":
            raise ModelError("UNIT_MISMATCH", element_id, "size.unit", "Sizes must use inches")
        area = size.width * size.height
        if not finite(area) or area <= 0:
            raise ModelError("INVALID_AREA", element_id, "size", "Area overflow or underflow prevents a reliable statistic")
        reference = references.get(element_id)
        if reference is not None and type(reference) is not AreaReference:
            raise ModelError("INVALID_TYPE", element_id, "reference", "Expected AreaReference")
        ratio = None if reference is None else area / reference.area
        if ratio is not None and not finite(ratio):
            raise ModelError("INVALID_AREA_RATIO", element_id, "reference", "Area ratio is not finite")
        candidate = None if ratio is None else ratio > threshold
        code = "REFERENCE_UNSPECIFIED" if candidate is None else ("OUTLIER_CANDIDATE" if candidate else "WITHIN_REFERENCE")
        result.append(OutlierObservation(element_id, size.width, size.height, area, reference, ratio, threshold, candidate, code))
    return tuple(result)
