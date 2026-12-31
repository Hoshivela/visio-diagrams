"""Finite integer-factor grids, without element ordering or layout selection."""
from dataclasses import dataclass
from math import isqrt

from .model import ModelError, finite


def _dimension(value, field, *, positive=False):
    if not finite(value) or value < 0 or (positive and value == 0):
        raise ModelError("INVALID_SIZE", "grid", field, "Expected a finite nonnegative dimension" if not positive else "Expected a finite positive dimension")


@dataclass(frozen=True)
class GridCandidate:
    rows: int
    columns: int
    slots: int
    transposed: bool

    def __post_init__(self):
        for name in ("rows", "columns", "slots"):
            if type(getattr(self, name)) is not int or getattr(self, name) < 1:
                raise ModelError("INVALID_GRID", "grid", name, "Expected a positive integer")
        if self.rows * self.columns != self.slots or type(self.transposed) is not bool or self.transposed != (self.rows > self.columns):
            raise ModelError("INVALID_GRID", "grid", "slots/transposed", "Slot count and transpose flag must agree with the rectangular factors")


@dataclass(frozen=True)
class GridPadding:
    left: float
    right: float
    top: float
    bottom: float

    def __post_init__(self):
        for name in ("left", "right", "top", "bottom"):
            _dimension(getattr(self, name), name)


@dataclass(frozen=True)
class GridExtent:
    width: float
    height: float
    unit: str = "in"

    def __post_init__(self):
        _dimension(self.width, "width", positive=True)
        _dimension(self.height, "height", positive=True)
        if self.unit != "in":
            raise ModelError("UNIT_MISMATCH", "grid", "unit", "P2 grid dimensions use inches")


def generate_grid_candidates(count):
    """Rows are positive proper divisors, ascending; 1 has its single 1x1 grid.

    This fixes the task examples: 6 -> 1x6, 2x3, 3x2 and 9 -> 1x9, 3x3.
    The N-by-1 terminal orientation is deliberately omitted for N > 1.
    Transposed means rows > columns relative to the canonical factor pair.
    At most 2*isqrt(N)-1 candidates for N > 1; no business IDs are accepted.
    """
    if type(count) is not int or count < 1:
        raise ModelError("INVALID_ELEMENT_COUNT", "grid", "count", "Expected a positive non-boolean integer")
    factors = set()
    for divisor in range(1, isqrt(count) + 1):
        if count % divisor == 0:
            factors.add(divisor)
            factors.add(count // divisor)
    if count > 1:
        factors.remove(count)
    return tuple(GridCandidate(rows, count // rows, count, rows > count // rows)
                 for rows in sorted(factors))


def grid_extent(grid, *, column_widths, row_heights, gap_x, gap_y, padding, unit="in"):
    """Compute a supplied rectangular envelope only; do not assign any element.

    Column widths and row heights must already come from the caller's explicit
    slot mapping. No node order, Block ownership, coordinates or final selection
    is inferred. Padding and gaps are explicit, with no new Block defaults.
    """
    if type(grid) is not GridCandidate or type(padding) is not GridPadding:
        raise ModelError("INVALID_TYPE", "grid", "grid/padding", "Expected GridCandidate and GridPadding")
    if not isinstance(column_widths, (tuple, list)) or not isinstance(row_heights, (tuple, list)):
        raise ModelError("INVALID_TYPE", "grid", "column_widths/row_heights", "Expected ordered dimension sequences")
    if len(column_widths) != grid.columns or len(row_heights) != grid.rows:
        raise ModelError("GRID_EXTENT_LENGTH", "grid", "column_widths/row_heights", "Dimensions must match the chosen grid")
    for name, values in (("column_widths", column_widths), ("row_heights", row_heights)):
        for index, value in enumerate(values):
            _dimension(value, f"{name}[{index}]", positive=True)
    _dimension(gap_x, "gap_x")
    _dimension(gap_y, "gap_y")
    return GridExtent(sum(column_widths) + (grid.columns - 1) * gap_x + padding.left + padding.right,
                      sum(row_heights) + (grid.rows - 1) * gap_y + padding.top + padding.bottom,
                      unit)
