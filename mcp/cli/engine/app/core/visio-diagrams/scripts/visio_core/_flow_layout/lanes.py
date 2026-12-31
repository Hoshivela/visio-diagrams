"""Responsibility metadata is independent of F4 ownership and edge roles."""
from sys import float_info
import re

from ..contracts import check_text
from ..errors import GenerationError
from ..swimlane_layout import DEFAULT_LANE_FILL, DEFAULT_HEADER_FILL

KEYS = {"lanes","lane_order","lane_gap","orientation","header_size","lane_size_policy",
        "cross_lane_channel_policy","node_lanes","movable_lanes","page_title"}
_FIELDS = {"lane_id","id","title","order","members","responsibility","fill","headerFill",
           "protected","min_thickness","orientation"}


def _require(ok, code, path, message):
    if not ok:
        raise GenerationError(code, message, "$.intent."+path)


def _size(value, path):
    _require(type(value) in (int,float) and 0 < value <= float_info.max,
             "INVALID_LANE_SIZE",path,"泳道尺寸须为正有限英寸值")
    return value


def build(plan):
    intent = plan["intent"]
    rows = intent.get("lanes")
    _require(isinstance(rows,list) and rows,"INVALID_LANES","lanes","需要非空泳道列表")
    if "page_title" in intent:
        title = intent["page_title"]
        _require(isinstance(title, str) and title.strip(), "INVALID_PAGE_TITLE", "page_title",
                 "泳道图的页面标题必须为非空文本")
        check_text(title, "$.intent.page_title")
    orientation = intent.get("orientation","horizontal")
    _require(orientation in ("vertical","horizontal"), "INVALID_LANE_ORIENTATION","orientation","泳道方向无效")
    policy = intent.get("cross_lane_channel_policy","auto")
    _require(policy in ("auto","perimeter"),"INVALID_LANE_CHANNEL_POLICY","cross_lane_channel_policy","未知通道策略")
    _require(intent.get("lane_size_policy","content")=="content","UNSUPPORTED_LANE_SIZE_POLICY",
             "lane_size_policy","本期支持内容自适应，单带可设最小厚度")
    for option in ("fold_after","fixed_positions","sequence_directions"):
        _require(option not in intent,"UNSUPPORTED_LANE_OPTION",option,"当前泳道不能组合该布局选项")
    lookup, seen, orders, owners = {}, set(), {}, {}
    nodes = {n["node_id"]:n for n in plan["nodes"]}

    def assign(n, key, path, corroborate=False):
        _require(isinstance(key,str) and key in lookup,"UNKNOWN_LANE",path,"节点引用未知泳道")
        _require(isinstance(n,str) and n in nodes,"UNKNOWN_LANE_MEMBER",path,"泳道引用未知节点")
        if n in owners:
            _require(corroborate and owners[n]==key,"DUPLICATE_LANE_OWNERSHIP",path,f"节点 {n} 的泳道重复或冲突")
        else:
            owners[n]=key
            lookup[key]["members"].append(n)

    for i,row in enumerate(rows):
        where=f"lanes[{i}]"
        _require(isinstance(row,dict),"INVALID_LANE",where,"泳道必须为对象")
        _require(not row.keys()-_FIELDS,"UNSUPPORTED_LANE_FIELD",where,"未知泳道字段 "+str(sorted(row.keys()-_FIELDS)))
        key = row.get("lane_id",row.get("id"))
        _require(isinstance(key,str) and key.strip() and row.get("id",key)==key,
                 "INVALID_LANE_ID",where,"泳道编号为空或别名不一致")
        check_text(key,"$.intent."+where+".lane_id",identifier=True)
        _require(key.casefold() not in seen,"DUPLICATE_LANE_ID",where,"重复泳道编号 "+key)
        seen.add(key.casefold())
        title = row.get("title")
        _require(isinstance(title,str) and title.strip(),"INVALID_LANE_TITLE",where,"须提供泳道标题")
        check_text(title,"$.intent."+where+".title")
        _require(row.get("orientation",orientation)==orientation,"INVALID_LANE_ORIENTATION",where,"同一张表方向须一致")
        protected=row.get("protected",False)
        _require(type(protected) is bool,"INVALID_LANE_PROTECTION",where,"保护标记须为布尔值")
        lane = dict(id=key,title=title,members=[],protected=protected,
                    min_thickness=_size(row.get("min_thickness",.92),where+".min_thickness"))
        for field,default in (("fill",DEFAULT_LANE_FILL),("headerFill",DEFAULT_HEADER_FILL)):
            color=row.get(field,default)
            _require(isinstance(color,str) and re.fullmatch("#[0-9a-fA-F]{6}",color),
                     "INVALID_LANE_COLOR",where+"."+field,"颜色须为六位 RGB")
            lane[field]=color.upper()
        if "order" in row:
            _require(type(row["order"]) is int,"INVALID_LANE_ORDER",where,"顺序须为整数")
            orders[key]=row["order"]
        lookup[key]=lane
        members=row.get("members",[])
        _require(isinstance(members,list),"INVALID_LANE_MEMBERS",where,"成员须为列表")
        for j,n in enumerate(members):
            assign(n,key,f"{where}.members[{j}]")

    order=list(lookup)
    if orders:
        _require(len(set(orders.values()))==len(order),"INVALID_LANE_ORDER","lanes","所有泳道须分别指定唯一顺序")
        order.sort(key=orders.get)
    explicit=intent.get("lane_order",order)
    _require(isinstance(explicit,list) and len(explicit)==len(order) and all(isinstance(k,str) for k in explicit)
             and set(explicit)==set(order) and (not orders or explicit==order),
             "INVALID_LANE_ORDER","lane_order","泳道顺序必须为完整无重复的显式排列")
    movable=intent.get("movable_lanes",[])
    _require(isinstance(movable,list) and all(isinstance(k,str) and k in lookup for k in movable),
             "UNKNOWN_LANE","movable_lanes","可调整泳道必须存在")
    mapping=intent.get("node_lanes",{})
    _require(isinstance(mapping,dict),"INVALID_LANE_MEMBERS","node_lanes","节点泳道映射须为对象")
    for n,key in mapping.items():
        assign(n,key,"node_lanes."+str(n),True)
    for n,node in nodes.items():
        attrs=node.get("attributes",{})
        for field in ("lane","lane_id"):
            if field in attrs:
                assign(n,attrs[field],f"nodes.{n}.{field}",True)
        _require(n in owners,"MISSING_LANE_OWNERSHIP","lanes",f"节点 {n} 缺少泳道，含 START 与 END 均须明确归属")
    return dict(orientation=orientation,lanes=[lookup[k] for k in explicit],ownership=owners,
                lane_order=explicit,order_source="lane_order" if "lane_order" in intent else "order" if orders else "list",
                lane_gap=_size(intent.get("lane_gap",.78),"lane_gap"),
                header_size=_size(intent["header_size"],"header_size") if "header_size" in intent else None,
                lane_size_policy="content",cross_lane_channel_policy=policy,movable_lanes=movable)


def attach(plan):
    if not KEYS.intersection(plan["intent"]):
        return
    try:
        plan["swimlane_plan"]=build(plan)
    except GenerationError as exc:
        plan["diagnostics"].append(dict(exc.diagnostic,reason=str(exc),severity="ERROR"))
        plan["status"]="INVALID"
