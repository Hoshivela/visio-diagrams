"""Independent local placement strategies using measured node dimensions."""
from collections import defaultdict
from itertools import combinations
from .errors import GenerationError


def _fail(message, **details):
    raise GenerationError("GROUP_LAYOUT_CONFLICT", message, "$.experimentalIntent.groupIntents", **details)


def _overlap(a, b):
    return a["x"] < b["x"] + b["w"] - 1e-7 and b["x"] < a["x"] + a["w"] - 1e-7 and a["y"] < b["y"] + b["h"] - 1e-7 and b["y"] < a["y"] + a["h"] - 1e-7


def infer_chain(members, edges):
    """Infer only a unique simple main chain; do not use IDs or array order as a tie breaker."""
    members = set(members)
    pairs = [(e["from"], e["to"]) for e in edges if e.get("role", "main") == "main" and e["from"] in members and e["to"] in members]
    if not pairs:
        _fail("No uniquely identifiable main chain; provide an explicit sequence")
    succ, pred = defaultdict(list), defaultdict(list)
    for a, b in pairs:
        succ[a].append(b); pred[b].append(a)
    involved = set(succ) | set(pred)
    roots = [x for x in involved if not pred[x]]
    if len(roots) != 1 or any(len(v) > 1 for v in [*succ.values(), *pred.values()]):
        _fail("Main relationships do not identify one unambiguous chain")
    seq, seen = [], set()
    x = roots[0]
    while x not in seen:
        seq.append(x); seen.add(x)
        if not succ[x]:
            break
        x = succ[x][0]
    if seen != involved or succ[seq[-1]]:
        _fail("Main chain is cyclic or disconnected")
    return seq


def plan_group(nodes, edges, intent, gap_scale=1.0, space_budget=None):
    """Return local rectangles and trace. Caller supplies a mapping of member IDs to measured boxes."""
    strategy = intent.get("layoutStrategy")
    if strategy not in ("horizontal_row", "vertical_column", "folded_chain"):
        _fail("Unknown group strategy", strategy=strategy)
    seq = list(intent.get("mainSequence") or infer_chain(nodes, edges))
    if not seq or len(seq) != len(set(seq)) or not set(seq) <= nodes.keys():
        _fail("Sequence contains missing or duplicate members")
    gap = float(intent.get("spacing", .8)) * gap_scale
    if gap < 0:
        _fail("Spacing must be nonnegative")
    if strategy == "folded_chain":
        pairs = {(e["from"], e["to"]) for e in edges if e.get("role", "main") == "main"}
        if any((a, b) not in pairs for a, b in zip(seq, seq[1:])):
            _fail("A folded sequence must follow actual directed main relationships")
        steps = list(intent.get("foldPolicy", {}).get("steps", []))
        if len(steps) != len(seq) - 1:
            _fail("Fold steps must match the number of main-chain relationships")
    else:
        direction = intent.get("direction", "right" if strategy == "horizontal_row" else "down")
        if direction not in (("right", "left") if strategy == "horizontal_row" else ("down", "up")):
            _fail("Direction is incompatible with strategy")
        steps = [direction] * (len(seq) - 1)
    alignment = intent.get("alignment", "center")
    if alignment not in ("center", "start", "end"):
        _fail("Alignment must be center, start or end", alignment=alignment)
    vectors = {"right": (1, 0), "left": (-1, 0), "down": (0, 1), "up": (0, -1),
               "down_left": (-1, 1), "down_right": (1, 1), "up_left": (-1, -1), "up_right": (1, -1)}
    result = {}
    first = nodes[seq[0]]
    cx, cy = 0., 0.
    result[seq[0]] = dict(x=-first["w"]/2, y=-first["h"]/2, w=first["w"], h=first["h"])
    for a, b, step in zip(seq, seq[1:], steps):
        if step not in vectors:
            _fail("Unknown fold direction", step=step)
        vx, vy = vectors[step]
        na, nb = nodes[a], nodes[b]
        cx += vx * ((na["w"] + nb["w"])/2 + gap)
        cy += vy * ((na["h"] + nb["h"])/2 + gap)
        result[b] = dict(x=cx-nb["w"]/2, y=cy-nb["h"]/2, w=nb["w"], h=nb["h"])
        # A closed fold can return to an occupied band. Extend the current
        # direction by measured dimensions; do not silently change its direction.
        for _ in range(len(seq)+1):
            if not any(_overlap(result[b], result[k]) for k in result if k != b):
                break
            cx += vx * (nb["w"]+gap)
            cy += vy * (nb["h"]+gap)
            result[b].update(x=cx-nb["w"]/2, y=cy-nb["h"]/2)
        else:
            _fail("Fold cannot be separated in its requested direction", node=b)
    if strategy in ("horizontal_row", "vertical_column"):
        axis, dim = ("y","h") if strategy == "horizontal_row" else ("x","w")
        maximum = max(result[k][dim] for k in seq)
        for key in seq:
            result[key][axis] = {"start":0., "center":(maximum-result[key][dim])/2,
                                 "end":maximum-result[key][dim]}[alignment]
    # A unique relation to an already placed node supplies a branch anchor. Refuse
    # indistinguishable branches rather than letting dict insertion order decide.
    pending = set(nodes) - set(seq)
    placed_order = list(seq)
    branch_order = list(intent.get("branchOrder", []))
    if len(branch_order) != len(set(branch_order)) or not set(branch_order) <= pending:
        _fail("Branch order contains missing or duplicate branch nodes")
    while pending:
        eligible = []
        for node in pending:
            anchors = {e["to"] if e["from"] == node else e["from"] for e in edges
                       if (e["from"] == node and e["to"] in result) or (e["to"] == node and e["from"] in result)}
            if len(anchors) == 1:
                eligible.append((node, next(iter(anchors))))
        if not eligible:
            _fail("Branch placement requires an unambiguous anchor or more intent", unresolved=list(pending))
        first_rank = min(placed_order.index(anchor) for _,anchor in eligible)
        candidates = [(node,anchor) for node,anchor in eligible if placed_order.index(anchor) == first_rank]
        if len(candidates) > 1:
            ranked = [(branch_order.index(node),node,anchor) for node,anchor in candidates if node in branch_order]
            if len(ranked) != len(candidates):
                _fail("Several branches share an anchor; provide branchOrder", unresolved=[n for n,_ in candidates])
            _,node,anchor=min(ranked)
        else:
            node,anchor=candidates[0]
        ref, n = result[anchor], nodes[node]
        for dx, dy in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            candidate = dict(x=ref["x"]+ref["w"]/2-n["w"]/2 + dx*((ref["w"]+n["w"])/2+gap),
                             y=ref["y"]+ref["h"]/2-n["h"]/2 + dy*((ref["h"]+n["h"])/2+gap), w=n["w"], h=n["h"])
            if not any(_overlap(candidate, r) for r in result.values()):
                result[node] = candidate
                break
        else:
            _fail("No local space for branch", node=node)
        pending.remove(node)
        placed_order.append(node)
    x0 = min(r["x"] for r in result.values()); y0 = min(r["y"] for r in result.values())
    for r in result.values():
        r["x"] -= x0; r["y"] -= y0
    allocated={}
    for axis,dim in (("x","w"),("y","h")):
        requested=(space_budget or {}).get(axis)
        if requested is None:continue
        natural=max(r[axis]+r[dim] for r in result.values())-min(r[axis] for r in result.values())
        if requested <= natural+1e-8:
            allocated[axis]={"minimumIn":natural,"requestedIn":requested,"actualIn":natural};continue
        centers={key:r[axis]+r[dim]/2 for key,r in result.items()}
        pivot=min(centers.values())
        if max(centers.values())-pivot < 1e-9:
            _fail("Space cannot be allocated without moving distinct nodes on this axis",axis=axis,requested=requested,minimum=natural)
        def extent(factor):
            return (max(pivot+(centers[k]-pivot)*factor+r[dim]/2 for k,r in result.items())-
                    min(pivot+(centers[k]-pivot)*factor-r[dim]/2 for k,r in result.items()))
        high=2.
        while extent(high)<requested:high*=2.
        low=1.
        for _ in range(60):
            mid=(low+high)/2
            if extent(mid)<requested:low=mid
            else:high=mid
        actual=extent(high)
        for k,r in result.items():r[axis]=pivot+(centers[k]-pivot)*high-r[dim]/2
        minimum=min(r[axis] for r in result.values())
        for r in result.values():r[axis]-=minimum
        allocated[axis]={"minimumIn":natural,"requestedIn":requested,"actualIn":actual,"stretchFactor":high}
    anchors = [(nodes[k]["position"]["x"] - r["x"], nodes[k]["position"]["y"] - r["y"]) for k,r in result.items() if nodes[k].get("position")]
    if anchors and any(abs(x-anchors[0][0]) > 1e-7 or abs(y-anchors[0][1]) > 1e-7 for x,y in anchors[1:]):
        _fail("Fixed node positions conflict with the requested local layout")
    return result, {"strategy":strategy, "sequence":seq, "steps":steps, "alignment":alignment,
                    "spacingIn":gap, "source":intent.get("source","default"),
                    "confidence":intent.get("confidence",1.0), "binding":intent.get("binding","soft"),
                    "inference":"configured sequence" if intent.get("mainSequence") else "unique directed main chain",
                    "fixedOrigin":anchors[0] if anchors else None,"spaceBudget":allocated}
