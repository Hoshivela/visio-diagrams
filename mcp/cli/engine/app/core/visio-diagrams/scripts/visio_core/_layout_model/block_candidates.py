"""P3 explicit grid envelopes and equal-height space requests, not borders."""
from collections.abc import Mapping
from dataclasses import dataclass

from .budget import BudgetExceeded, BudgetSnapshot, BudgetTracker
from .goal_execution import ExecutionDiagnostic, GeometryOverlay
from .grids import GridCandidate, GridExtent, GridPadding, grid_extent
from .model import ConstraintKind, GeometryProperty, LayoutModel, MemberRef, ModelError, RefKind, finite
from .size_groups import SizeMinimum, SizeRelation


@dataclass(frozen=True)
class ElementSlot:
    element_id: str
    row: int
    column: int

    def __post_init__(self):
        if not isinstance(self.element_id, str) or not self.element_id:
            raise ModelError("INVALID_SLOT", "slot", "element_id", "Supply an explicit business element ID")
        if any(type(x) is not int or x < 0 for x in (self.row, self.column)):
            raise ModelError("INVALID_SLOT", self.element_id, "row/column", "Use explicit zero-based nonnegative indices")


@dataclass(frozen=True)
class BlockGridInput:
    block_id: str
    grid: GridCandidate
    slots: tuple[ElementSlot, ...]
    gap_x: float
    gap_y: float
    padding: GridPadding
    max_width: float | None = None
    max_height: float | None = None
    unit: str = "in"

    def __post_init__(self):
        object.__setattr__(self, "slots", tuple(self.slots))
        if type(self.grid) is not GridCandidate or type(self.padding) is not GridPadding or any(type(x) is not ElementSlot for x in self.slots):
            raise ModelError("INVALID_BLOCK_GRID", self.block_id, "grid/slots/padding", "Use typed explicit grid inputs")
        for name in ("gap_x", "gap_y"):
            if not finite(getattr(self, name)) or getattr(self, name) < 0:
                raise ModelError("INVALID_BLOCK_GRID", self.block_id, name, "Gap must be finite and nonnegative")
        for name in ("max_width", "max_height"):
            value = getattr(self, name)
            if value is not None and (not finite(value) or value <= 0):
                raise ModelError("INVALID_BLOCK_GRID", self.block_id, name, "An optional hard cap must be positive and finite")
        if self.unit != "in":
            raise ModelError("UNIT_MISMATCH", self.block_id, "unit", "P3 envelopes use inches")


@dataclass(frozen=True)
class BlockEnvelope:
    block_id: str
    input: BlockGridInput
    extent: GridExtent
    required_extra_height: float | None = None


@dataclass(frozen=True)
class HeightAssessment:
    status: str
    feasible: bool | None
    relation: SizeRelation
    inputs: tuple[BlockGridInput, ...]
    envelopes: tuple[BlockEnvelope, ...]
    target_height: float | None
    diagnostics: tuple[ExecutionDiagnostic, ...]
    budget: BudgetSnapshot
    requires_p4_space_application: bool = True


def assess_sibling_heights(model, relation, inputs, minima, overlay, *, tracker, model_size_unit=None):
    """Use caller-owned slots to assess a common minimum height and extra space.

    Interior equal heights must already be present in the dimension overlay.
    Widths may remain independent. No slots, padding distribution or XY are
    guessed; positive extra height is only a request for a later P4 operation.
    """
    if (type(model) is not LayoutModel or type(relation) is not SizeRelation or
            relation.property is not GeometryProperty.HEIGHT or any(t.kind is not RefKind.BLOCK for t in relation.targets)
            or type(overlay) is not GeometryOverlay or not isinstance(minima, Mapping) or type(tracker) is not BudgetTracker):
        raise ModelError("INVALID_HEIGHT_INPUT", "height", "inputs", "Supply P1 model, P2 Block-height relation, explicit minima and P3 overlay/tracker")
    if model_size_unit not in (None, "in"):
        raise ModelError("UNIT_MISMATCH", "height", "model_size_unit", "P1 size units require an explicit inches declaration or prior conversion")
    inputs = tuple(inputs)
    if any(type(x) is not BlockGridInput for x in inputs):
        raise ModelError("INVALID_HEIGHT_INPUT", "height", "inputs", "Expected BlockGridInput")
    targets = tuple(target.id for target in relation.targets)
    if len({row.block_id for row in inputs}) != len(inputs) or set(targets) != {row.block_id for row in inputs}:
        raise ModelError("HEIGHT_SCOPE_MISMATCH", relation.id, "inputs", "Supply exactly one explicit grid per related Block")
    blocks = {block.id: block for block in model.blocks}
    if any(key not in blocks for key in targets):
        raise ModelError("UNKNOWN_BLOCK", relation.id, "targets", "Related Block is not in the model")
    elements = {element.id: element for element in model.elements}
    summaries, notes, heights, target_height = [], [], [], None
    claim_unknown = False
    failed = unknown = False

    def issue(code, owner, reason, property=GeometryProperty.HEIGHT):
        notes.append(ExecutionDiagnostic(code, owner, property, (), reason))

    def finish(status, feasible):
        return HeightAssessment(status, feasible, relation, inputs, tuple(summaries), target_height, tuple(notes), tracker.snapshot())
    try:
        tracker.check()
        if len({blocks[key].parent_id for key in targets}) != 1:
            issue("NOT_SIBLING_BLOCKS", relation.id, "Only direct siblings have this count/equal-height interpretation")
            return finish("UNKNOWN", None)
        for row in inputs:
            tracker.consume_evaluation()
            block_ref = MemberRef(RefKind.BLOCK, row.block_id)
            for goal in model.goals:
                for access in goal.access:
                    for prop in (GeometryProperty.WIDTH, GeometryProperty.HEIGHT):
                        if access.target == block_ref and prop in access.writes | access.protects:
                            claim_unknown = True
                            notes.append(ExecutionDiagnostic("EXISTING_BLOCK_PROPERTY_CLAIM", row.block_id, prop, (goal.id,),
                                "Existing Block write/protection has no verified current numeric geometry; envelope is retained but feasibility is unknown"))
            block = blocks[row.block_id]
            member_ids = tuple(ref.id for ref in block.members)
            if not member_ids or any(ref.kind is not RefKind.ELEMENT for ref in block.members):
                unknown = True
                issue("NESTED_COUNT_DEFERRED", block.id, "Empty or nested/mixed membership has no approved counting rule")
                continue
            coordinates = [(slot.row, slot.column) for slot in row.slots]
            if (row.grid.slots != len(member_ids) or len(row.slots) != len(member_ids)
                    or {slot.element_id for slot in row.slots} != set(member_ids)
                    or len(set(coordinates)) != len(coordinates)
                    or any(slot.row >= row.grid.rows or slot.column >= row.grid.columns for slot in row.slots)):
                failed = True
                issue("INVALID_EXPLICIT_SLOTS", block.id, "Each direct member must occupy exactly one explicitly supplied grid slot")
                continue
            widths, row_heights = [0.0] * row.grid.columns, [0.0] * row.grid.rows
            ready = True
            for slot in row.slots:
                tracker.check()
                ref = MemberRef(RefKind.ELEMENT, slot.element_id)
                minimum = minima.get(slot.element_id)
                height = overlay.value(ref, GeometryProperty.HEIGHT)
                width = overlay.value(ref, GeometryProperty.WIDTH)
                if type(minimum) is not SizeMinimum or height is None:
                    ready = False
                    unknown = True
                    issue("INTERNAL_DIMENSION_UNKNOWN", slot.element_id, "Need measured minimum and explicitly coordinated internal height")
                    continue
                item = elements[slot.element_id]
                if any(constraint.kind is ConstraintKind.HARD for constraint in item.constraints):
                    ready = False
                    unknown = True
                    issue("OPAQUE_HARD_CONSTRAINT", item.id, "Descriptive P1 hard constraints require explicit mapping before geometry can be certified", None)
                    continue
                if model_size_unit is None and (item.min_width is not None or item.min_height is not None):
                    ready = False
                    unknown = True
                    issue("MODEL_SIZE_UNIT_UNKNOWN", item.id, "P1 recorded minima cannot be compared with physical inches without an explicit unit declaration", None)
                    continue
                if width is None:
                    for goal in model.goals:
                        for access in goal.access:
                            if access.target == ref and GeometryProperty.WIDTH in access.writes | access.protects:
                                claim_unknown = True
                                notes.append(ExecutionDiagnostic("EXISTING_ELEMENT_WIDTH_CLAIM", item.id, GeometryProperty.WIDTH, (goal.id,),
                                    "Measured minimum width is not the verified protected/current width; the envelope is only a provisional requirement"))
                width = minimum.width if width is None else width
                minimum_width = max(minimum.width, item.min_width or 0)
                minimum_height = max(minimum.height, item.min_height or 0)
                if width < minimum_width or height < minimum_height:
                    failed = True
                    ready = False
                    issue("CONTENT_MINIMUM_VIOLATION", slot.element_id, "An envelope cannot conceal an undersized element")
                    continue
                heights.append(height)
                widths[slot.column] = max(widths[slot.column], width)
                row_heights[slot.row] = max(row_heights[slot.row], height)
            if ready:
                try:
                    extent = grid_extent(row.grid, column_widths=tuple(widths), row_heights=tuple(row_heights),
                                         gap_x=row.gap_x, gap_y=row.gap_y, padding=row.padding)
                except ModelError as error:
                    if error.code != "INVALID_SIZE":
                        raise
                    failed = True
                    issue("ENVELOPE_ARITHMETIC_FAILED", block.id, str(error), None)
                    continue
                summaries.append(BlockEnvelope(block.id, row, extent))
                if row.max_width is not None and extent.width > row.max_width:
                    failed = True
                    issue("BLOCK_WIDTH_CAP_EXCEEDED", block.id, "Explicit grid envelope exceeds the caller's hard width cap", GeometryProperty.WIDTH)
        if len(set(heights)) > 1:
            failed = True
            issue("INTERNAL_HEIGHT_NOT_UNIFIED", relation.id, "Sibling count rule also requires equal internal element heights")
        if failed or unknown or len(summaries) != len(inputs):
            return finish("INFEASIBLE" if failed else "UNKNOWN", False if failed else None)
        # Equality's minimum containing height is explicitly defined as the max
        # of these complete candidate envelopes, not an arbitrary conflict merge.
        minimum_common = max(summary.extent.height for summary in summaries)
        target_height = minimum_common if relation.target_size is None else relation.target_size
        if target_height < minimum_common:
            issue("BLOCK_HEIGHT_TARGET_TOO_SMALL", relation.id, "Explicit equal-height target cannot contain every candidate envelope")
            return finish("INFEASIBLE", False)
        summaries = [BlockEnvelope(summary.block_id, summary.input, summary.extent, target_height - summary.extent.height)
                     for summary in summaries]
        for summary in summaries:
            tracker.check()
            if summary.input.max_height is not None and target_height > summary.input.max_height:
                failed = True
                issue("BLOCK_HEIGHT_CAP_EXCEEDED", summary.block_id, "The common height requirement exceeds an explicit hard cap")
        if claim_unknown and not failed:
            return finish("UNKNOWN", None)
        return finish("INFEASIBLE" if failed else "FEASIBLE_SPACE_REQUEST", not failed)
    except BudgetExceeded as error:
        issue(error.code, "budget", error.reason)
        return finish("BUDGET_EXHAUSTED", None)
