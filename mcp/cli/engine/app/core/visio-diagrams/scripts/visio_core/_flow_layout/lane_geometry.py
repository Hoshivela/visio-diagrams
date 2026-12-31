"""Lane-constrained grid. Axes are length along the band and depth across it."""
from collections import defaultdict, deque
from copy import deepcopy

from ..contracts import check_number
from ..errors import GenerationError
from ..swimlane_layout import HEADER_POINTS
from ..text_layout import WindowsFont, minimum_wrap_width, source_text, text_frame, wrap_text


def _rect(u,v,length,depth,vertical):
    x,y,w,h = (v,u,depth,length) if vertical else (u,v,length,depth)
    return dict(x=round(x,9),y=round(y,9),w=round(w,9),h=round(h,9))


def _slots(plan, spec, spend):
    """Use the logical chain and all forward branches, including empty paths.
    Cross-sequence jumps may guide placement only if they leave the DAG intact.
    """
    owner = spec["ownership"]
    along = (plan["layout_direction"]=="right") == (spec["orientation"]=="horizontal")
    after = {n:[] for n in owner}
    before = {n:[] for n in owner}
    targets = {n:set() for n in owner}
    jumps = []
    returning = {e["source"] for e in plan["edge_intents"] if "BACKTRACK" in e["roles"]}

    def depend(a,b):
        if b not in after[a]:
            after[a].append(b)
            before[b].append(a)

    for e in plan["edge_intents"]:
        spend()
        a,b=e["source"],e["target"]
        if not {"BACKTRACK","CYCLE_CLOSING"}.isdisjoint(e["roles"]):
            continue
        targets[a].add(b)
        if "CROSS_SEQUENCE" in e["roles"]:
            jumps.append((a,b))
        else:
            depend(a,b)
    for seq in plan["sequence_regions"]:
        chain=[m["node_id"] for m in sorted(seq["members"],key=lambda m:m["member_order"])]
        for a,b in zip(chain,chain[1:]):
            depend(a,b)
    for a,b in jumps:
        seen=set()
        stack=[b]
        while stack:
            n=stack.pop()
            if n not in seen:
                spend(1+len(after[n]))
                seen.add(n)
                stack.extend(after[n])
        if a not in seen:
            depend(a,b)
    jump_set=set(jumps)
    orders=plan["intent"].get("branch_order",{})
    for a,order in orders.items():
        if (a not in after or not isinstance(order,list) or len(set(order))!=len(order)
                or set(order)-targets[a] or set(order)-set(after[a])):
            raise GenerationError("INVALID_BRANCH_ORDER","泳道分叉顺序须引用真实前向出边",a)
        after[a]=list(dict.fromkeys(order+after[a]))
    remaining={n:len(v) for n,v in before.items()}
    ready=deque(n["node_id"] for n in plan["nodes"] if not remaining[n["node_id"]])
    slots={}
    used=defaultdict(set)
    while ready:
        n=ready.popleft()
        spend(1+len(after[n]))
        lane=owner[n]
        local=[v for v in before[n] if owner[v]==lane]
        if along:
            u=max((slots[p][0]+int(owner[p]==lane) for p in before[n]),default=0)
            v=slots[local[0]][1] if local else 0
            while (u,v) in used[lane]:
                spend()
                if not local and before[n]:
                    # Repeated handoffs need fresh tracks along the border.
                    u+=1
                else:
                    v+=1
        else:
            # On a perpendicular flow keep a returning side branch on
            # the other side of the spine from subsequent forward work.
            side = -1 if n in returning and not local else 1
            u=max((slots[p][0]+side*int((p,n) in jump_set) for p in before[n]),default=0)
            v=max((slots[p][1]+1 for p in local),default=0)
            while (u,v) in used[lane]:
                spend()
                u+=side
        slots[n]=(u,v)
        used[lane].add((u,v))
        for child in after[n]:
            remaining[child]-=1
            if remaining[child]==0:
                ready.append(child)
    if len(slots)!=len(owner):
        raise GenerationError("UNRESOLVED_LANE_ORDER","前向依赖仍有环，不能自行选择回退边")
    return slots


def _offsets(extent,gap):
    offsets={}
    total=0.
    for k in sorted(extent):
        offsets[k]=total+extent[k]/2
        total+=extent[k]+gap
    return offsets,max(0.,total-gap)


def _headings(spec, depths, vertical, family):
    rows=spec["lanes"]
    header=spec["header_size"] or (.68 if vertical else 1.52)
    with WindowsFont(family) as font:
        for row in rows:
            minimum=minimum_wrap_width(font,row["title"],HEADER_POINTS,True)+.20
            if vertical:
                depths[row["id"]]=max(depths[row["id"]],minimum)
            else:
                header=max(header,minimum)
        for row in rows:
            key=row["id"]
            width=depths[key] if vertical else header
            title=wrap_text(font,row["title"],HEADER_POINTS,True,width-.08,key)
            row["title_measurement"]=dict(height=title["height"],text=title["text"],points=HEADER_POINTS)
            thickness=title["height"]+.24
            if vertical:
                header=max(header,thickness)
            else:
                depths[key]=max(depths[key],thickness)
    return header


def _page_title(page, text, family, margin):
    """Measure a separate native text shape above the entire swimlane list."""
    points = page["titleFontSize"]
    with WindowsFont(family) as font:
        width = max(page["width"] - 2*margin, minimum_wrap_width(font, text, points, True) + .12)
        fit = wrap_text(font, text, points, True, width - .08, "$.content.title")
    frame = dict(x=margin, y=margin, w=width, h=fit["height"] + .10,
                 text=fit["text"], fontSize=points, bold=True, _lineHeight=fit["lineHeight"])
    page.update(width=width + 2*margin, title=frame["text"], sourceTitle=source_text(text), _title=frame)
    return frame["h"] + margin


def place(plan, measured, previous, scene):
    spec=deepcopy(plan["swimlane_plan"])
    opts=plan["intent"]
    vertical=spec["orientation"]=="vertical"
    along=(plan["layout_direction"]=="down")==vertical
    def spend(amount=1):
        if scene["steps"]+amount>scene["step_limit"]:
            raise GenerationError("LAYOUT_BUDGET_EXHAUSTED","泳道布局工作量超过上限")
        scene["steps"]+=amount

    scene["step_limit"]=plan["budget"]["max_layout_steps"]
    gap=opts.get("gap",1.22)
    branch=opts.get("branch_gap",opts.get("region_gap",1.12))
    margin=opts.get("margin",.42)
    pad=spec["lane_gap"]
    for key,value in (("gap",gap),("branch_gap",branch),("margin",margin)):
        check_number(value,key,positive=True)
    strategy=dict(orientation=spec["orientation"],lane_order=spec["lane_order"],direction=plan["layout_direction"],
                  gap=gap,branch_gap=branch,pad=pad,margin=margin,header_size=spec["header_size"],
                  branch_order=opts.get("branch_order",{}))
    scene["strategy"]=strategy
    slots=_slots(plan,spec,spend)
    nodes={n["id"]:deepcopy(n) for n in measured["nodes"]}
    width,height=("h","w") if vertical else ("w","h")
    widths=defaultdict(float)
    heights=defaultdict(lambda:defaultdict(float))
    for n,(u,v) in slots.items():
        lane=spec["ownership"][n]
        widths[u]=max(widths[u],nodes[n][width])
        heights[lane][v]=max(heights[lane][v],nodes[n][height])

    centers,length=_offsets(widths,gap if along else branch)
    depths,levels={},{}
    for row in spec["lanes"]:
        key=row["id"]
        levels[key],inner=_offsets(heights[key],branch if along else gap)
        depths[key]=max(row["min_thickness"],inner+2*pad)
    header=_headings(spec,depths,vertical,measured["fontFamily"])
    prev=previous or {}
    if prev and prev.get("flow_id")!=plan["flow_id"]:
        raise GenerationError("PREVIOUS_FLOW_MISMATCH","历史几何来自另一个流程")
    old={r["id"]:r for r in prev.get("swimlanes",())}
    # Branch preferences are local. Only an explicit change to global
    # orientation, order or spacing changes the placement coordinate system.
    stable=bool(old) and all(prev.get("strategy",{}).get(k)==v for k,v in strategy.items()
                             if k!="branch_order")
    scene["slots"]={n:list(p) for n,p in slots.items()}
    prior={n["id"]:n for n in prev.get("nodes",())}
    if stable:
        first=next(iter(old.values()))
        header=max(header,first["header"][width])
        length=max(length,first["content"][width]-2*pad)
        for key in depths:
            # Never shrink other bands as a side effect of a local text edit.
            depths[key]=max(depths[key],old[key][height])
    whole=_rect(0.,0.,header+length+2*(pad+margin),sum(depths.values())+2*margin,vertical)
    page=scene["page"]=dict(width=whole["w"],height=whole["h"],title="",titleFontSize=16)
    reserve=0.
    if "page_title" in opts:
        reserve=_page_title(page,opts["page_title"],measured["fontFamily"],margin)
        page["height"]+=reserve
    # The list uses local axes. Move both its headers and activities down on the page.
    origin=margin+(reserve if vertical else 0.)
    offset=margin+(0. if vertical else reserve)
    if stable and abs(next(iter(old.values()))["y"]-margin-reserve)>1e-7:
        stable=False
    rows=[]
    for row in spec["lanes"]:
        key=row["id"]
        depth=depths[key]
        frame=_rect(origin,offset,header+length+2*pad,depth,vertical)
        heading=_rect(origin,offset,header,depth,vertical)
        content=_rect(origin+header,offset,length+2*pad,depth,vertical)
        row.update(frame,orientation=spec["orientation"],header=heading,content=content)
        rows.append(row)
        if key in old:
            moved = any(abs(old[key][k]-row[k])>1e-7 for k in ("x","y"))
            if moved and (row["protected"] or (stable and key not in spec["movable_lanes"])):
                raise GenerationError("LANE_STABILITY_CONFLICT","新增内容会移动未授权泳道",key)
        for n in row["members"]:
            spend()
            u,v=slots[n]
            node=nodes[n]
            pos=_rect(origin+header+pad+centers[u]-node[width]/2,
                      offset+pad+levels[key][v]-node[height]/2,node[width],node[height],vertical)
            node.update(pos)
        offset+=depth
    if stable:
        for row in rows:
            key=row["id"]
            same = (row["members"]==old[key]["members"] and
                    all(n in prior for n in row["members"]) and
                    all(prev.get("slots",{}).get(n)==scene["slots"][n] for n in row["members"]) and
                    all(nodes[n][d]==prior[n][d] for n in row["members"] for d in ("w","h")))
            if same and row["x"]==old[key]["x"] and row["y"]==old[key]["y"]:
                for n in row["members"]:
                    nodes[n].update(x=prior[n]["x"],y=prior[n]["y"])
                    scene["preserved"].append(n)
    for row in rows:
        box=row["content"]
        for n in row["members"]:
            node=nodes[n]
            if any(node[q]<box[q]-1.e-7 or node[q]+node[d]>box[q]+box[d]+1.e-7 for q,d in (("x","w"),("y","h"))):
                raise GenerationError("LANE_STABILITY_CONFLICT","节点不能在保留位置的同时留在内容区",n)
            node["_textFrame"]=text_frame(node)
    scene["nodes"]=list(nodes.values())
    scene["swimlanes"]=rows
    for seq in plan["sequence_regions"]:
        ids=[m["node_id"] for m in seq["members"]]
        if ids:
            data=[nodes[n] for n in ids]
            x=min(n["x"] for n in data)
            y=min(n["y"] for n in data)
            scene["regions"].append(dict(sequence_id=seq["sequence_id"],direction=plan["layout_direction"],
                node_ids=ids,insertion_point=seq["insertion_point"],
                bounds=dict(x=x,y=y,w=max(n["x"]+n["w"] for n in data)-x,h=max(n["y"]+n["h"] for n in data)-y)))
    return scene
