"""F5.2 native-inch sequence geometry. Inputs and previous versions are read-only."""
from collections import defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass

from ..contracts import check_number
from ..errors import GenerationError
from ..text_layout import text_frame
from .measure import measure
from . import lane_geometry

_AXES = {"right": 0, "down": 1}
_JUMPS = {"CROSS_SEQUENCE", "BACKTRACK", "CYCLE_CLOSING"}


@dataclass
class _Span:
    # Local dimensions and alignment line. Neither a Shape nor an architecture Block.
    size: tuple
    center: tuple
    points: dict


def _leaf(node):
    return _Span((node["w"], node["h"]), (node["w"]/2, node["h"]/2),
                 {node["id"]: (0., 0.)})


def _xy(axis, main, side):
    return (main, side) if axis == 0 else (side, main)


class _Composer:
    def __init__(self, plan, nodes):
        self.nodes = nodes
        self.specials = [n["node_id"] for n in plan["nodes"] if n["kind"] in ("START", "END")]
        self.steps = 0
        self.limit = plan.get("budget", {}).get("max_layout_steps", 1_000_000)
        self.opts = plan.get("intent", {})
        self.direction = self.opts.get("direction", plan.get("layout_direction", "down"))
        self.axis = _AXES[self.direction]
        self.gap = self.opts.get("gap", .86)
        self.branch_gap = self.opts.get("branch_gap", .67)
        self.region_gap = self.opts.get("region_gap", 1.18)
        self.margin = self.opts.get("margin", .72)
        self.fold = self.opts.get("fold_after")
        if self.fold is not None and (type(self.fold) is not int or self.fold < 2):
            raise GenerationError("INVALID_FOLD", "折返段长度至少为 2")
        for key in ("gap", "branch_gap", "region_gap", "margin"):
            check_number(getattr(self, key), key, positive=True)
        self.sequences = {s["sequence_id"]: s for s in plan["sequence_regions"]}
        self.relations = defaultdict(list)
        for row in plan["branch_regions"]:
            self.relations[row["parent_sequence_id"]].append(row)
        self.edges = [(e["source"], e["target"]) for e in plan["edge_intents"]
                      if _JUMPS.isdisjoint(e["roles"])]
        self.direct = set(self.edges)
        self.out = defaultdict(dict)
        for a, b in self.edges:
            self.out[a].setdefault(b, len(self.out[a]))
        for fork, order in self.opts.get("branch_order", {}).items():
            if not isinstance(order, list) or len(set(order)) != len(order) or set(order) - self.out[fork].keys():
                raise GenerationError("INVALID_BRANCH_ORDER", "分支顺序必须引用实际出边目标且不可重复", fork)
            self.out[fork] = {b:i for i, b in enumerate(dict.fromkeys([*order, *self.out[fork]]))}
        self.spans = {}
        self.directions = self.opts.get("sequence_directions", {})
        if self.directions.keys() - self.sequences.keys() or set(self.directions.values()) - _AXES.keys():
            raise GenerationError("INVALID_SEQUENCE_DIRECTION", "序列方向必须指定现有序列和合法方向")

    def spend(self, n=1):
        if self.steps + n > self.limit:
            raise GenerationError("LAYOUT_BUDGET_EXHAUSTED", "布局工作量超过上限",
                                  completed=self.steps, maximum=self.limit)
        self.steps += n

    def join(self, parts, axis, gap):
        """Concatenate spans along one axis and align their perpendicular spines."""
        if len(parts) == 1:
            return parts[0]
        self.spend(sum(len(p.points) for p in parts))
        side = 1 - axis
        mid = max(p.center[side] for p in parts)
        extent = mid + max(p.size[side] - p.center[side] for p in parts)
        cursor, positions = 0., {}
        for p in parts:
            dx, dy = _xy(axis, cursor, mid - p.center[side])
            positions.update((k, (x + dx, y + dy)) for k, (x, y) in p.points.items())
            cursor += p.size[axis] + gap
        depth = cursor - gap
        return _Span(_xy(axis, depth, extent), _xy(axis, depth / 2, mid), positions)

    def line(self, parts, axis):
        if not self.fold or len(parts) <= self.fold:
            return self.join(parts, axis, self.gap)
        runs = []
        for start in range(0, len(parts), self.fold):
            section = parts[start:start + self.fold]
            reverse = bool(len(runs) % 2)
            run = self.join(section[::-1] if reverse else section, axis, self.gap)
            runs.append(run)
        # Align the last short run to the side of the preceding turn.
        full = max(r.size[axis] for r in runs)
        for i, run in enumerate(runs):
            center = run.size[axis] - full/2 if i % 2 else full/2
            runs[i] = _Span(run.size, _xy(axis, center, run.center[1-axis]), run.points)
        return self.join(runs, 1-axis, self.branch_gap)

    def branches(self, fork, merge, lanes, axis):
        # Read direction follows explicit intent, then original outgoing edge order.
        rank = self.out[fork]
        def priority(lane):
            return min((rank[n] for n in lane.points if n in rank), default=len(rank))
        lanes.sort(key=priority)
        band = self.join(lanes, 1-axis, self.branch_gap)
        if (fork, merge) not in self.direct:
            return band
        # Reserve a through channel for the real direct edge. No geometric
        # representation of an empty Sequence is created.
        side = 1-axis
        across = max(_leaf(self.nodes[n]).size[side] for n in (fork, merge))
        offset = across/2 + self.branch_gap/2
        first = rank[merge] <= priority(lanes[0])
        dx, dy = _xy(axis, 0., offset if first else 0.)
        return _Span(_xy(axis, band.size[axis], band.size[side] + offset),
                     _xy(axis, band.size[axis]/2, 0. if first else band.size[side] + offset),
                     {k:(x+dx, y+dy) for k,(x,y) in band.points.items()})

    def sequence(self, sid):
        seq = self.sequences[sid]
        members = [m["node_id"] for m in sorted(seq["members"], key=lambda m:m["member_order"])]
        if not members:
            return
        axis = _AXES[self.directions.get(sid, self.direction)]
        index = {n:i for i,n in enumerate(members)}
        end_at = defaultdict(list)
        for rel in self.relations[sid]:
            fork = rel["fork_node_id"]
            stop = index.get(rel["merge_node_id"], len(members))
            # An early-merge fork may live in an ancestor. Its promoted
            # prefix then spans [0, insertion_point), possibly empty.
            begin = rel["insertion_point"] if fork in index else 0
            if (fork in index and begin != index[fork]+1) or (fork not in index and stop != rel["insertion_point"]):
                raise GenerationError("INVALID_INSERTION_POINT", "分支跨度与插入位置冲突", sid)
            end_at[stop].append((begin, rel))
        stack = []
        # A nested fork can converge on the ancestor's merge after
        # this sequence's last member. Compose its branches at the end.
        for i, name in enumerate([*members, None]):
            for begin, rel in sorted(end_at[i], key=lambda item: -item[0]):
                lanes = [self.spans[s] for s in rel["child_sequence_ids"]]
                prefix = []
                while stack and stack[-1][0] >= begin:
                    prefix.append(stack.pop()[1])
                if prefix:
                    lanes.append(self.line(prefix[::-1], axis))
                if lanes:
                    stack.append((begin, self.branches(rel["fork_node_id"], rel["merge_node_id"], lanes, axis)))
            if name is not None:
                self.spend()
                stack.append((i, _leaf(self.nodes[name])))
        self.spans[sid] = self.line([p for _, p in stack], axis)

    def compose(self):
        self.spend(len(self.edges) + len(self.sequences))
        children = defaultdict(list)
        for sid, row in self.sequences.items():
            children[row["parent_sequence_id"]].append(sid)
        order = list(children[None])
        for sid in order:
            order.extend(children[sid])
        # Bottom up, independent of input list ordering and L-number values.
        for sid in reversed(order):
            self.sequence(sid)
        units = [self.spans[sid] for sid in children[None] if sid in self.spans]
        units.extend(_leaf(self.nodes[n]) for n in self.specials)
        owner = {n:i for i,p in enumerate(units) for n in p.points}
        if set(owner) != self.nodes.keys() or len(owner) != sum(len(p.points) for p in units):
            raise GenerationError("INCOMPLETE_GEOMETRY", "节点覆盖或唯一归属不完整")
        incoming, outgoing = defaultdict(list), defaultdict(list)
        for a, b in self.edges:
            u, v = owner[a], owner[b]
            if u != v:
                outgoing[u].append(v)
                incoming[v].append(u)
        # Rank only roots and special terminals. Real jumps and closing
        # connections are preserved by the router but never merge regions.
        first = dict.fromkeys(owner[n] for pair in self.edges for n in pair)
        first.update(dict.fromkeys(owner[n] for n in self.nodes))
        seen, flows = set(), []
        for u in first:
            if u in seen:
                continue
            group = [u]
            seen.add(u)
            for v in group:
                for peer in incoming[v] + outgoing[v]:
                    if peer not in seen:
                        seen.add(peer)
                        group.append(peer)
            counts = {v:len(incoming[v]) for v in group}
            ready = deque(v for v in group if not counts[v])
            layers, rank = defaultdict(list), defaultdict(int)
            while ready:
                v = ready.popleft()
                layers[rank[v]].append(units[v])
                for w in outgoing[v]:
                    rank[w] = max(rank[w], rank[v]+1)
                    counts[w] -= 1
                    if not counts[w]:
                        ready.append(w)
            if any(counts.values()):
                raise GenerationError("UNRESOLVED_ROOT_BOUNDARY", "根序列边界无法形成可布局的有向关系")
            bands = [self.join(level, 1-self.axis, self.branch_gap) for level in layers.values()]
            flows.append(self.join(bands, self.axis, self.gap))
        return self.join(flows, 1-self.axis, self.region_gap)


def _bounds(ids, items):
    x, y = min(items[n]["x"] for n in ids), min(items[n]["y"] for n in ids)
    return dict(x=x, y=y, w=max(items[n]["x"]+items[n]["w"] for n in ids)-x,
                h=max(items[n]["y"]+items[n]["h"] for n in ids)-y)


def _overlaps(a, b):
    return all(a[k] < b[k]+b[d]-1e-9 and b[k] < a[k]+a[d]-1e-9
               for k,d in (("x","w"), ("y","h")))


def _preserve(ctx, previous, scene):
    """Retain unaffected positions. A resized or redirected region may move as a unit."""
    nodes = ctx.nodes
    fixed = ctx.opts.get("fixed_positions", {})
    for name, point in fixed.items():
        node = nodes[name]
        for key in ("x", "y"):
            check_number(point[key], name)
            node[key] = point[key]
    if not previous or previous.get("status") != "COMPLETE":
        return
    if previous["flow_id"] != scene["flow_id"]:
        raise GenerationError("PREVIOUS_FLOW_MISMATCH", "历史几何来自另一个流程")
    if previous.get("strategy") != scene["strategy"]:
        return  # Explicit global direction, spacing, folding or lane order changed.
    old = {n["id"]:n for n in previous["nodes"]}
    old_regions = {r["sequence_id"]:r for r in previous["regions"]}
    by_members = {frozenset(r["node_ids"]):r for r in previous["regions"]}
    changed = []
    reserved = set(fixed)
    for sid, span in reversed(ctx.spans.items()):
        # F4 may reassign sibling identifiers after a new first member.
        # Test only this Sequence's surviving members, so a child reorder
        # never invalidates its siblings, and a deletion leaves its gap.
        prior = by_members.get(frozenset(span.points), old_regions.get(sid))
        if not prior:
            continue
        direction = ctx.directions.get(sid, ctx.direction)
        own = {m["node_id"] for m in ctx.sequences[sid]["members"]}
        before = [n for n in prior["node_ids"] if n in own]
        after = [n for n in span.points if n in own and n in old]
        if direction != prior["direction"] or before != after:
            group = [n for n in span.points if n not in reserved]
            if group:
                changed.append(group)
                reserved.update(group)
    stable = [nodes[n] for n in fixed]
    for name, node in nodes.items():
        if name in reserved:
            continue
        if name in old and (node["w"], node["h"]) == (old[name]["w"], old[name]["h"]):
            node.update(x=old[name]["x"], y=old[name]["y"])
            stable.append(node)
            scene["preserved"].append(name)
        else:
            changed.append([name])
    for group in changed:
        box = _bounds(group, nodes)
        prior_ids = [n for n in group if n in old]
        start = _bounds(prior_ids, old) if prior_ids else box
        x = max(ctx.margin, start["x"]+(start["w"]-box["w"])/2)
        y = max(ctx.margin, start["y"]+(start["h"]-box["h"])/2)
        # One local placement and at most four side alternatives per obstacle,
        # charged to the same budget. Never displace the stable complement.
        def candidates():
            yield x, y
            alternatives = set()
            for n in stable:
                for left in (n["x"] - ctx.branch_gap - box["w"], n["x"] + n["w"] + ctx.branch_gap):
                    if left >= ctx.margin:
                        alternatives.add((left, y))
                for top in (n["y"] - ctx.branch_gap - box["h"], n["y"] + n["h"] + ctx.branch_gap):
                    if top >= ctx.margin:
                        alternatives.add((x, top))
            yield from sorted(alternatives, key=lambda p:(abs(p[0]-x)+abs(p[1]-y),p))
        for left, top in candidates():
            proposed = dict(box, x=left, y=top)
            ctx.spend(1 + len(stable))
            if not any(_overlaps(proposed, obstacle) for obstacle in stable):
                for n in group:
                    nodes[n]["x"] += left-box["x"]
                    nodes[n]["y"] += top-box["y"]
                    stable.append(nodes[n])
                break
        else:
            raise GenerationError("LOCAL_PLACEMENT_BLOCKED", "无法在保留原有节点时安排本次修改")


def layout(plan, measured, *, previous=None):
    """Map verified F4 relations to an ordinary top-left, single-page native scene."""
    scene = dict(status=measured["status"], nodes=[], page={}, fontFamily=measured["fontFamily"],
                 flow_id=plan.get("flow_id"), regions=[], preserved=[], unit="in",
                 diagnostics=deepcopy(measured["diagnostics"]), steps=0)
    if measured["status"] != "COMPLETE":
        return scene
    if "swimlane_plan" in plan or "hierarchy_plan" in plan:
        try:
            if "hierarchy_plan" in plan:
                from . import tree_geometry
                return tree_geometry.place(plan,measured,previous,scene)
            return lane_geometry.place(plan,measured,previous,scene)
        except GenerationError as exc:
            scene["status"] = "PARTIAL" if exc.diagnostic["code"] in {
                "LAYOUT_BUDGET_EXHAUSTED","LANE_STABILITY_CONFLICT","UNRESOLVED_LANE_ORDER",
                "TREE_FIXED_CONFLICT"} else "INVALID"
            scene["diagnostics"].append(exc.diagnostic)
            return scene
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            code = "INVALID_TREE_GEOMETRY" if "hierarchy_plan" in plan else "INVALID_LANE_GEOMETRY"
            scene.update(status="INVALID",diagnostics=[dict(code=code,message=str(exc))])
            return scene
    nodes = {n["id"]:deepcopy(n) for n in measured["nodes"]}
    ctx = None
    try:
        ctx = _Composer(plan, nodes)
        scene["strategy"] = dict(direction=ctx.direction, gap=ctx.gap, branch_gap=ctx.branch_gap,
                                 region_gap=ctx.region_gap, margin=ctx.margin, fold_after=ctx.fold,
                                 branch_order=deepcopy(ctx.opts.get("branch_order", {})))
        composite = ctx.compose()
        for name, (x, y) in composite.points.items():
            nodes[name].update(x=round(x+ctx.margin, 10), y=round(y+ctx.margin, 10))
        _preserve(ctx, previous, scene)
        for node in nodes.values():
            node["_textFrame"] = text_frame(node)
        scene["nodes"] = list(nodes.values())
        old = (previous or {}).get("page", {})
        scene["page"] = dict(width=max(old.get("width", 0.), max(n["x"]+n["w"] for n in nodes.values())+ctx.margin),
                             height=max(old.get("height", 0.), max(n["y"]+n["h"] for n in nodes.values())+ctx.margin),
                             title="", titleFontSize=16)
        for sid, span in ctx.spans.items():
            seq = ctx.sequences[sid]
            scene["regions"].append(dict(sequence_id=sid, direction=ctx.directions.get(sid, ctx.direction),
                                         bounds=_bounds(span.points, nodes), insertion_point=seq["insertion_point"],
                                         node_ids=list(span.points)))
        # Sweep actual visible rectangles, including fixed and retained ones.
        active = []
        axis, extent = (("x","w"), ("y","h"))[ctx.axis]
        for node in sorted(nodes.values(), key=lambda n:n[axis]):
            ctx.spend(1+len(active))
            active = [n for n in active if n[axis]+n[extent] > node[axis]]
            for other in active:
                if _overlaps(node, other):
                    raise GenerationError("FLOW_NODE_OVERLAP", "固定或保留的节点发生重叠",
                                          node["id"], other=other["id"])
            active.append(node)
    except GenerationError as exc:
        scene["diagnostics"].append(exc.diagnostic)
        scene["status"] = "PARTIAL" if exc.diagnostic["code"] in {
            "LAYOUT_BUDGET_EXHAUSTED", "LOCAL_PLACEMENT_BLOCKED", "UNRESOLVED_ROOT_BOUNDARY"} else "INVALID"
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        scene.update(status="INVALID", diagnostics=[dict(code="INVALID_FLOW_GEOMETRY", message=str(exc))])
    if ctx:
        scene["steps"] = ctx.steps
        scene["step_limit"] = ctx.limit
        if scene["status"] == "PARTIAL" and not scene["nodes"]:
            scene["completed_local_regions"] = [
                dict(sequence_id=sid, size=list(span.size), positions={n:list(p) for n,p in span.points.items()})
                for sid, span in ctx.spans.items()]
    return scene
