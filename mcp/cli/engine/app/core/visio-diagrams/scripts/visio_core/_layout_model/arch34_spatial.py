"""Private ARCH34 constraints in global, Y-up inches. No coordinate ownership."""
from dataclasses import dataclass
from decimal import Decimal

from ..semantic_layout import ALIGNMENT_TOLERANCE_IN
from .coordinates import GlobalRect
from .model import (ConstraintKind, GeometryProperty as P, Goal, GoalDependency,
                    MemberRef, PropertyAccess, RefKind, Source, SourceKind)


@dataclass(frozen=True)
class Region:
    id: str
    groups: tuple
    frame: GlobalRect


@dataclass(frozen=True)
class Check:
    id: str
    kind: str
    axis: str
    subjects: tuple
    values: tuple
    error: float | None
    limit: float
    met: bool
    source: str
    binding: str = "hard"


def envelope(rectangles):
    rows = tuple(rectangles)
    x, y = min(r.x for r in rows), min(r.y for r in rows)
    return GlobalRect(x, y, max(r.x + r.w for r in rows) - x, max(r.y + r.h for r in rows) - y)


def regions_for(semantic, frames):
    return tuple(Region(row["id"], tuple(row["groups"]), envelope(frames[k] for k in row["groups"]))
                 for row in semantic.regions)


def extent_check(axis, subjects, values, limit):
    """Compare physical spans, never the individual members of a composite region."""
    values = tuple(values)
    numbers = tuple(Decimal(str(v)) for v in values)
    largest = max(numbers)
    error = (largest - min(numbers)) / largest if largest > 0 else None
    return Check("extent." + axis, "region_extent", axis, tuple(subjects), values,
                 float(error) if error is not None else None, limit,
                 min(numbers) > 0 and error <= Decimal(str(limit)), "semantic.equalExtents")


def spatial_checks(semantic, alignments, frames):
    regions = regions_for(semantic, frames)
    region_boxes = {r.id: r.frame for r in regions}
    checks = []
    for index, row in enumerate(semantic.macro_relations, 1):
        pair = row["first"], row["second"]
        a, b = (frames[k] for k in pair)
        kind = row["relation"]
        # Order operands so that an above relation measures from U(second) to D(first).
        if kind == "above":
            axis, gap = "y", a.y - (b.y + b.h)
        elif kind == "left_of":
            axis, gap = "x", b.x - (a.x + a.w)
        else:
            raise ValueError("Unsupported frozen relation " + kind)
        minimum = row["corridor"]
        # Addition in the same order as placement avoids cancellation at exact contact.
        met = (a.y >= b.y + b.h + minimum if axis == "y" else b.x >= a.x + a.w + minimum)
        checks.append(Check(f"R{index}", kind, axis, pair, (gap,), max(0., minimum-gap), minimum,
                            met, "semantic_layout.from_public derived corridor"))
    for row in semantic.region_constraints:
        axis, names = row["axis"], row["regions"]
        sizes = [getattr(region_boxes[k], "w" if axis == "x" else "h") for k in names]
        checks.append(extent_check(axis, names, sizes, row["relativeTolerance"]))
    for index, row in enumerate(alignments, 1):
        pair = row["first"], row["second"]
        edge = row["edge"]
        values = tuple({"left": r.x, "bottom": r.y, "top": r.y + r.h}[edge]
                       for r in (frames[k] for k in pair))
        difference = abs(Decimal(str(values[0])) - Decimal(str(values[1])))
        checks.append(Check(f"A{index}", "align_" + edge, "x" if edge == "left" else "y", pair,
                            values, float(difference), ALIGNMENT_TOLERANCE_IN,
                            difference <= Decimal(str(ALIGNMENT_TOLERANCE_IN)), "semantic.alignments"))
    return regions, tuple(checks)


def element(name):
    return MemberRef(RefKind.ELEMENT, name)


def read_goal(name, kind, members, dependencies, reads, source):
    """Read-only candidate computations. Only the last P4 position operation can write."""
    refs = tuple(element(k) for k in dict.fromkeys(members))
    access = tuple(PropertyAccess(ref, reads=reads, protects=(P.WIDTH, P.HEIGHT, P.INTERNAL_ORDER))
                   for ref in refs)
    return Goal(name, kind, refs, access, Source(SourceKind.AGENT, source), ConstraintKind.HARD,
                tuple(GoalDependency(dep) for dep in dependencies))


def spatial_goals(intent, regions, checks):
    by_group = {g.id: tuple(g.members) for g in intent.groups}
    for key in intent.semantic.reading_order:
        yield read_goal("layout." + key, "ordered_layout", by_group[key], (),
                        (P.WIDTH, P.HEIGHT, P.INTERNAL_ORDER), "$.layout.semantic.groupLayouts")
    for r in regions:
        yield read_goal("region." + r.id, "frame_union", [k for g in r.groups for k in by_group[g]],
                        ["layout." + g for g in r.groups], (P.BOUNDS,), "$.layout.semantic.regions")
    by_region = {r.id: r.groups for r in regions}
    for check in checks:
        extent = check.kind == "region_extent"
        keys = [g for name in check.subjects for g in (by_region[name] if extent else (name,))]
        dependencies = [("region." if extent else "layout.") + s for s in check.subjects]
        yield read_goal(check.id, check.kind, [k for g in keys for k in by_group[g]], dependencies,
                        (P.BOUNDS, P.X if check.axis == "x" else P.Y), check.source)
