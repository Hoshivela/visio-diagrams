"""Internal, pure draft request analysis. No registration in the generation service."""
from collections import Counter
from copy import deepcopy
from math import isfinite
import json

from .graphs import analyze_architecture, analyze_flow, analyze_tree, check_successors, check_group_cycles

SCHEMA = "visio.request/0.1-draft"
PATHS = dict(flow="F.flow", swimlane="F.lanes", tree="F.tree", architecture="P.layout")
LAYOUT = dict(direction=("down", "right"), orientation=("horizontal", "vertical"),
              return_route=("perimeter",), width_policy=("individual", "level_fit"),
              leaf_orientation=("horizontal", "vertical"), relative=list, align_top=list,
              equal_height=list, semantic=dict)
DELIVERY = dict(purpose=("production", "fixture"), verification=("formal", "offline"),
                splitPolicy=("single_sheet", "auto"), splitCount="count", min_font_pt="size",
                target_width_mm="size", target_height_mm="size")
VERSION = dict(document="key", branch="key", base="key", expected_selected="pointer",
               expected_head="pointer")
ROWS = dict(nodes=dict(id="id", text="text", kind=("start", "end", "decision", "process"), lane="id"),
            edges={"from": "id", "to": "id", "id": "id", "label": str,
                   "role": ("return", "business", "data", "shared", "main", "auxiliary"), "basis": ("pending", "test")},
            groups=dict(id="id", title="text", members=list, mode=("visual", "native"),
                        axis=("horizontal", "vertical")),
            lanes=dict(id="id", title="text", responsibility=str))
REQUIRED = dict(nodes=("id", "text"), edges=("from", "to"), groups=("id", "title", "members"),
                lanes=("id", "title"))
PORTS = {"port", "ports", "source_port", "target_port", "physical_ports", "fromPort", "toPort",
         "from_port", "to_port"}
GAPS = {"combined_span": "无法声明多组连同间距的组合跨度",
        "align_bottom": "草案没有底对齐字段", "equal_spacing": "草案没有等间距字段"}


def valid_id(value):
    return isinstance(value, str) and bool(value) and not any(c.isspace() for c in value)


def valid(value, rule):
    if isinstance(rule, tuple):
        return value in rule
    if isinstance(rule, type):
        return type(value) is rule
    if rule == "text":
        return isinstance(value, str) and bool(value.strip())
    if rule == "id":
        return valid_id(value)
    if rule == "size":
        return (type(value) is int and value > 0 or
                type(value) is float and isfinite(value) and value > 0)
    if rule == "count":
        return type(value) is int and 1 <= value <= 8
    if rule == "pointer" and value is None:
        return True
    return valid_id(value) and value not in (".", "..") and not set(value).intersection("/\\:")


def _allowed(rule):
    if isinstance(rule, tuple):
        return "以下值之一（" + "、".join(rule) + "）"
    return {str: "字符串", list: "数组", dict: "JSON 对象", bool: "布尔值 true 或 false",
            "text": "非空且不全为空白的文字", "id": "不含空白的非空标识",
            "size": "大于零的有限数值", "count": "1 到 8 的整数",
            "key": "不含空白、斜杠、反斜杠和冒号的有效标识（不能用 . 或 ..）",
            "pointer": "有效版本标识或 null"}[rule]


class Review:
    def __init__(self, q):
        self.q = q
        self.kind = self.plan = None
        self.topology = "NOT_RUN"
        self.defaults, self.reasons, self.trace, self.sources = [], [], [], []
        self.facts = {}
        self.mapping = dict(auto_ids={}, records={})
        self.rows = {}
        self.checked = {}
        self.unnamed = {}
        self.emphasis = []
        self.layout = {}
        self.delivery = {}

    def issue(self, code, path, reason, ids=(), level="INVALID"):
        self.reasons.append(dict(code=code, path=path, reason=reason, ids=list(ids), level=level))

    def ask(self, code, path, reason, ids=()):
        self.issue(code, path, reason, ids, "PARTIAL")

    def gap(self, code, path, reason, level="UNSUPPORTED"):
        self.issue(code, path, reason, level=level)

    def default(self, obj, key, value, path, source="draft"):
        if key not in obj:
            obj[key] = value
            self.defaults.append(dict(path=path + "." + key, value=value, source=source))
        return obj[key]

    def describe(self, ids):
        labels = {n["id"]: n["text"] for n in self.checked.get("nodes", [])
                  if "id" in n and "text" in n}
        return "、".join(f"「{labels[k]}」({k})" if k in labels and labels[k] != k else k for k in ids)

    def missing(self, path, key, row):
        if path.startswith("$.content.edges[") and key in ("from", "to"):
            label = f"条件「{row['label']}」下，" if row.get("label") else ""
            if key == "to" and "from" in row:
                name = self.describe([row["from"]])
                target = "退回哪一步" if row.get("role") == "return" else "进入哪一步"
                return f"{label}{name}后应{target}？"
            if key == "from" and "to" in row:
                return f"{label}从哪一步到{self.describe([row['to']])}？"
        return "请补充 " + path + "." + key

    def clarification(self, pending):
        # Keep individual field diagnostics, but name each anonymous relation only once.
        grouped = {}
        handled = set()
        for path, (description, source) in self.unnamed.items():
            grouped.setdefault(source, []).append(description)
            handled.add(("MISSING_EDGE_ID", path + ".id"))
            handled.add((source, path + ".basis"))
        parts = []
        for source, descriptions in grouped.items():
            separate = "分别" if len(descriptions) > 1 else ""
            clause = "请为 " + "、".join(descriptions) + separate + "提供稳定 ID"
            if source:
                named = [k for i in pending if i["code"] == source for k in i["ids"]]
                scope = "这些关系" if len(descriptions) > 1 else "该关系"
                if named:
                    scope += "以及 " + "、".join(named) + " "
                if source == "PENDING_RELATIONS":
                    clause += "，并确认" + scope + "的方向和条件"
                else:
                    clause += "，并确认" + scope + "涉及的测试假设能否用于生产"
                handled.add((source, "$.content.edges"))
            parts.append(clause + "。")
        for item in pending:
            if (item["code"], item["path"]) in handled:
                continue
            ids = "、".join(item["ids"])
            if item["code"] == "MISSING_SUCCESSOR":
                parts.append(ids + " 各自接到哪一步，还是就此结束？")
            else:
                parts.append(item["reason"] + ("（" + ids + "）" if ids else "") + "。")
        return "".join(dict.fromkeys(parts))

    def finish(self, state=None):
        order = ("INVALID", "UNSUPPORTED", "PARTIAL", "UNVERIFIED", "INFO")
        issues = sorted(self.reasons, key=lambda i: order.index(i["level"]))
        levels = {i["level"] for i in issues}
        status = state or next((x for x in ("INVALID", "PARTIAL") if x in levels), "COMPLETE")
        blocked = status in ("NOT_HANDLED", "INVALID") or "UNSUPPORTED" in levels
        action = ("STOP" if blocked else "CLARIFY" if status == "PARTIAL" else
                  "STOP" if "UNVERIFIED" in levels else "READY_FOR_COMPARE")
        pending = [i for i in issues if i["level"] == "PARTIAL"]
        questions = []
        if action == "CLARIFY" and self.unnamed and len(pending) > 1:
            questions = [self.clarification(pending)]
        elif action == "CLARIFY":
            questions = ["；".join(dict.fromkeys(i["reason"] + ("（" + self.describe(i["ids"]) + "）"
                          if i["ids"] else "") for i in pending))]
        coverage = next((x for x in ("UNSUPPORTED", "UNVERIFIED") if x in levels),
                        "SEMANTICS_ONLY" if action == "READY_FOR_COMPARE" else "NOT_ASSESSED")
        receipt = dict(input=status, topology=self.topology, capability=coverage, action=action,
                       diagram_type=self.kind, planned_engine=self.plan, engine=None, reasons=issues,
                       affected=list(dict.fromkeys(k for i in issues for k in i["ids"])),
                       execution="NOT_RUN", quality="NOT_RUN", native="NOT_RUN", deliverable=False,
                       stored=False, wrote_version=False, files=[])
        return dict(receipt=receipt, normalized=self.q, mapping=self.mapping, facts=self.facts,
                    derivation=self.trace, defaults=self.defaults, questions=questions,
                    pending=pending, analysis_sources=self.sources)

    def fields(self, obj, path, rules, required=()):
        if not isinstance(obj, dict):
            self.issue("INVALID_OBJECT", path, "请改为含命名字段的 JSON 对象")
            return {}
        ok = {}
        for key, value in obj.items():
            where = path + "." + key
            if key in PORTS:
                self.issue("UNSUPPORTED_PHYSICAL_PORTS", where, "不能保留指定物理端口",
                           [obj["id"]] if valid_id(obj.get("id")) else [], "UNSUPPORTED")
            elif path == "$.layout_intent" and key in GAPS:
                self.gap("UNSUPPORTED_LAYOUT_INTENT", where, GAPS[key])
            elif key not in rules:
                self.issue("UNKNOWN_FIELD", where, f"未定义字段 {key}。请核对拼写，本处允许 " + "、".join(rules))
            elif not valid(value, rules[key]):
                code = ("INVALID_ID" if rules[key] in ("id", "key", "pointer") else
                        "EMPTY_TEXT" if rules[key] == "text" else "INVALID_VALUE")
                if rules[key] is dict:
                    code = "INVALID_OBJECT"
                key_id = obj.get("id")
                self.issue(code, where, f"请将 {key} 改为" + _allowed(rules[key]),
                           [key_id] if valid_id(key_id) else [])
            else:
                ok[key] = value
        for key in required:
            if key not in obj:
                self.ask("MISSING_FIELD", path + "." + key, self.missing(path, key, ok))
        return ok

    def parse(self, declared):
        q = self.q
        self.fields(q, "$", dict(schema=str, operation=str, diagram_type=str, content=dict,
                    layout_intent=dict, visual_intent=dict, delivery=dict, version=dict), ("content",))
        for name, rules in (("layout_intent", LAYOUT), ("delivery", DELIVERY),
                            ("visual_intent", dict(distinguish_roles=bool, emphasize=list)),
                            ("version", VERSION)):
            obj = q.get(name, {})
            if not isinstance(obj, dict):
                continue
            parsed = self.fields(obj, "$." + name, rules,
                                 ("document", "branch") if name == "version" and name in q else ())
            if name == "layout_intent":
                self.layout = q.setdefault(name, obj)
            if name == "delivery":
                self.delivery = q.setdefault(name, obj)
                self.default(obj, "purpose", "production", "$.delivery")
                self.default(obj, "verification", "formal", "$.delivery")
                self.default(obj, "splitPolicy", "auto" if parsed.get("splitCount", 1) > 1
                             else "single_sheet", "$.delivery", "page request")
                if obj["splitPolicy"] == "single_sheet" and parsed.get("splitCount", 1) > 1:
                    self.issue("SPLIT_CONFLICT", "$.delivery.splitCount", "单画布与多页数冲突")
                for field in ("splitPolicy", "target_width_mm", "target_height_mm", "min_font_pt"):
                    if field in parsed and (field != "splitPolicy" or obj[field] == "auto"):
                        self.gap("UNSUPPORTED_DELIVERY", "$.delivery." + field, "本阶段无法承诺分页或交付尺度")
                if obj["splitPolicy"] == "auto" and "splitPolicy" not in parsed:
                    self.gap("UNSUPPORTED_DELIVERY", "$.delivery.splitCount", "本阶段不支持分页")
            if name == "visual_intent":
                self.emphasis = parsed.get("emphasize", [])
        content = self.fields(q.get("content") if isinstance(q.get("content"), dict) else {}, "$.content",
                              dict(title="text", **dict.fromkeys(ROWS, list)), ("nodes",))
        self.rows = {k: content.get(k, []) for k in ROWS}
        if "nodes" in content and not content["nodes"]:
            self.issue("EMPTY_NODES", "$.content.nodes", "节点列表不能为空")
        if "edges" not in content and isinstance(q.get("content"), dict) and "edges" not in q["content"]:
            self.ask("MISSING_EDGES", "$.content.edges", "请明确连线或确认无连线")
        if declared is not None:
            actual = len(self.rows["nodes"])
            if type(declared) is not int or declared < 1:
                self.issue("INVALID_COUNT", "context.declared_node_count", "总数须为正整数")
            elif "nodes" in content:
                self.facts["counts"] = [declared, actual]
                if declared != actual:
                    self.ask("COUNT_MISMATCH", "$.content.nodes", f"请确认声明总数 {declared} 与明细 {actual} 哪个为准")
        self.records(content)

    def records(self, content):
        seen = {}
        for kind, rows in self.rows.items():
            self.checked[kind] = []
            for index, row in enumerate(rows):
                path = f"$.content.{kind}[{index}]"
                data = self.fields(row, path, ROWS[kind], REQUIRED[kind])
                self.checked[kind].append(data)
                if "id" not in data:
                    continue
                key = data["id"]
                if key in seen:
                    self.issue("DUPLICATE_ID", path + ".id", "标识已用于 " + seen[key], [key])
                seen[key] = path
        self.mapping["records"] = seen
        edges = self.rows["edges"]
        pairs = Counter((e["from"], e["to"]) for e in edges if isinstance(e, dict)
                        and valid_id(e.get("from")) and valid_id(e.get("to")))
        nodes = {n["id"] for n in self.rows["nodes"] if isinstance(n, dict) and valid_id(n.get("id"))}
        self.facts.update(explicit=[], test=[], pending=[])
        for i, e in enumerate(edges):
            if not isinstance(e, dict):
                continue
            path = f"$.content.edges[{i}]"
            for key in ("from", "to"):
                if valid_id(e.get(key)) and e[key] not in nodes:
                    self.issue("UNKNOWN_ENDPOINT", path + "." + key,
                               "请引用 content.nodes 中已有的节点 ID，或补充对应业务步骤", [e[key]])
            complete = valid_id(e.get("from")) and valid_id(e.get("to"))
            stable = "version" in self.q or (complete and pairs[e["from"], e["to"]] > 1)
            if "id" not in e and stable:
                self.ask("MISSING_EDGE_ID", path + ".id", f"请给并行或跨版本关系 {path} 稳定标识")
                desc = f"edges[{i}]"
                if complete:
                    label = "，" + e["label"] if isinstance(e.get("label"), str) and e["label"] else ""
                    desc += f"（{e['from']}→{e['to']}{label}）"
                self.unnamed[path] = (desc, None)
            elif "id" not in e and complete and e["from"] in nodes and e["to"] in nodes:
                key = f"edge-{i+1}"
                while key in seen or key in self.emphasis:
                    key += "_"
                e["id"] = key
                seen[key] = path
                self.mapping["auto_ids"][path] = key
            if valid_id(e.get("id")) and e.get("basis", "explicit") in ("test", "pending", "explicit"):
                self.facts[e.get("basis", "explicit")].append(e["id"])
        for basis, code, message in (("pending", "PENDING_RELATIONS", "请确认未决关系的方向及条件"),
                                     ("test", "UNCONFIRMED_TEST", "生产请求须确认测试关系")):
            if basis == "test" and self.delivery.get("purpose") == "fixture":
                continue
            for i, edge in enumerate(self.checked["edges"]):
                if edge.get("basis") != basis or valid_id(edges[i].get("id")):
                    continue
                path = f"$.content.edges[{i}]"
                self.ask(code, path + ".basis", message + f"（edges[{i}]）")
                if path in self.unnamed:
                    self.unnamed[path] = (self.unnamed[path][0], code)
            if self.facts[basis]:
                self.ask(code, "$.content.edges", message, self.facts[basis])
        edge_ids = {k for k, v in seen.items() if v.startswith("$.content.edges[")}
        self.references(self.emphasis, edge_ids, "$.visual_intent.emphasize", "UNKNOWN_EDGE")
        self.complete_rows = all(isinstance(x, dict) and valid_id(x.get("id"))
                                 and all(k in x for k in REQUIRED[key])
                                 for key, rows in self.rows.items() for x in rows)
        self.have_graph = "edges" in content and "nodes" in content

    def references(self, items, allowed, path, code):
        seen = set()
        for i, item in enumerate(items):
            if not valid_id(item) or item not in allowed or item in seen:
                self.issue(code, f"{path}[{i}]", "引用非法、重复或不存在", [item] if valid_id(item) else [])
            else:
                seen.add(item)

    def invalid(self):
        return any(i["level"] == "INVALID" for i in self.reasons)

    def route(self):
        nodes, edges = self.rows["nodes"], self.rows["edges"]
        blocked = self.invalid()
        explicit = self.q.get("diagram_type")
        if explicit is not None and not isinstance(explicit, str):
            return
        if explicit is not None and explicit not in PATHS:
            self.gap("UNKNOWN_DIAGRAM_TYPE", "$.diagram_type", "请核对图类，当前支持 " + "、".join(PATHS))
            return
        # Read only validated signals. Text and edge IDs are not type evidence.
        signals = []
        for i, node in enumerate(self.checked["nodes"]):
            if "kind" in node:
                signals.append(("flow", f"$.content.nodes[{i}].kind", node.get("id")))
            if "lane" in node:
                signals.append(("swimlane", f"$.content.nodes[{i}].lane", node.get("id")))
        for i, edge in enumerate(self.checked["edges"]):
            if "role" in edge:
                signals.append(("flow" if edge["role"] == "return" else "architecture",
                                f"$.content.edges[{i}].role", edge.get("id")))
        if self.rows["lanes"]:
            signals.append(("swimlane", "$.content.lanes", None))
        if self.rows["groups"]:
            signals.append(("architecture", "$.content.groups", None))
        types = {x[0] for x in signals}
        if "swimlane" in types:
            types.discard("flow")
        self.kind = explicit
        if not explicit and blocked:
            return
        if not explicit and len(types) == 1:
            self.kind = next(iter(types))
            if self.kind == "swimlane" and not any(x[0] == "flow" for x in signals):
                # Without process signals, infer a handoff only from known endpoints and owners.
                lanes = {n["id"]: n.get("lane") for n in nodes if "id" in n}
                known = {lane["id"] for lane in self.rows["lanes"] if "id" in lane}
                if (len(lanes) != len(nodes) or not all(key in known for key in lanes.values())
                        or not all(e.get("from") in lanes and e.get("to") in lanes for e in edges)
                        or not any(lanes[e["from"]] != lanes[e["to"]] for e in edges)):
                    self.kind = None
        if any(i["code"] == "UNSUPPORTED_PHYSICAL_PORTS" for i in self.reasons):
            self.kind = explicit
            return
        if self.kind:
            if not blocked:
                self.trace.append(dict(rule="explicit" if explicit else "business signals",
                                       diagram_type=self.kind, evidence=[x[1] for x in signals]))
            for kind, path, key in signals:
                if kind != self.kind and not (kind == "flow" and self.kind == "swimlane"):
                    self.issue("TYPE_TOPOLOGY_CONFLICT", path, "业务事实与所选图类冲突", [key] if key else [])
        if not self.kind:
            if self.rows["groups"] and self.rows["lanes"]:
                self.issue("TYPE_TOPOLOGY_CONFLICT", "$.content", "不能同时声明静态分组和职责泳道")
            elif not any(i["level"] == "UNSUPPORTED" for i in self.reasons):
                self.ask("AMBIGUOUS_DIAGRAM", "$.diagram_type", "请确认表达流程交接、直属层级还是组件关系")
            return
        if blocked:
            self.kind = None
            return
        if not self.complete_rows:
            return
        self.q["diagram_type"] = self.kind
        layout = self.layout
        allowed = dict(flow={"direction", "return_route"}, swimlane={"direction", "orientation", "return_route"},
                       tree={"direction", "width_policy", "leaf_orientation"},
                       architecture={"relative", "align_top", "equal_height", "semantic"})
        for key in layout:
            if key in LAYOUT and key not in allowed[self.kind]:
                self.issue("LAYOUT_TYPE_CONFLICT", "$.layout_intent." + key, "此约束不适用所选图类")
        if self.kind == "swimlane":
            self.default(layout, "orientation", "horizontal", "$.layout_intent", "F.lanes")
        if self.kind != "architecture":
            self.default(layout, "direction", "right" if layout.get("orientation") == "horizontal"
                         else "down", "$.layout_intent", "F.plan")
        if self.kind in ("flow", "swimlane"):
            for i, n in enumerate(nodes):
                self.default(n, "kind", "process", f"$.content.nodes[{i}]")
        if self.kind == "tree":
            self.default(layout, "leaf_orientation", "horizontal", "$.layout_intent", "F.hierarchy")
            for key, value in (("leaf_orientation", "vertical"), ("width_policy", "level_fit")):
                if layout["direction"] == "right" and layout.get(key) == value:
                    self.issue("DIRECTION_CONFLICT", "$.layout_intent." + key, "此策略要求向下展开")
        if not any(i["level"] in ("INVALID", "UNSUPPORTED") for i in self.reasons):
            self.plan = PATHS[self.kind]


def analyze_request(request, *, declared_node_count=None):
    """Analyze JSON data only. Optional source count stays outside the draft schema."""
    a = Review(None)
    if not isinstance(request, dict):
        a.issue("INVALID_OBJECT", "$", "请求须为对象")
        return a.finish()
    if "schema" not in request or request["schema"] == "visio.diagram/1.0":
        a.issue("NOT_HANDLED", "$.schema", "旧格式或未声明契约，内部模块不接管", level="INFO")
        return a.finish("NOT_HANDLED")
    if request["schema"] != SCHEMA:
        a.issue("UNKNOWN_SCHEMA", "$.schema", "无法识别契约")
        return a.finish()
    try:
        json.dumps(request, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        delivery = request.get("delivery")
        field = next((k for k, v in delivery.items() if type(v) is float and not isfinite(v)),
                     None) if isinstance(delivery, dict) else None
        a.issue("INVALID_JSON", "$.delivery." + field if field else "$", "仅接受有限且可序列化的 JSON 数据")
        return a.finish()
    a.q = deepcopy(request)
    if not isinstance(a.default(a.q, "operation", "generate", "$"), str):
        a.issue("INVALID_VALUE", "$.operation", "操作须为字符串")
        return a.finish()
    if a.q["operation"] != "generate":
        a.gap("UNSUPPORTED_OPERATION", "$.operation", "本阶段仅分析 generate")
        return a.finish("NOT_HANDLED")
    a.parse(declared_node_count)
    a.route()
    if a.rows["groups"]:
        check_group_cycles(a)
    is_flow = a.kind in ("flow", "swimlane")
    ready = is_flow and not a.invalid() and a.have_graph and check_successors(a)
    if not a.complete_rows or a.invalid() or (is_flow and not ready):
        a.trace.append(dict(rule="未运行完整拓扑分析，记录不全或存在矛盾",
                            paths=list(dict.fromkeys(i["path"] for i in a.reasons))))
    elif a.kind and not any(i["code"] == "UNSUPPORTED_PHYSICAL_PORTS" for i in a.reasons):
        if a.kind == "architecture":
            analyze_architecture(a)
        elif not a.have_graph:
            a.trace.append(dict(rule="缺节点表或关系表，未判断后继或运行拓扑分析"))
        elif a.kind == "tree":
            analyze_tree(a)
        elif ready:
            analyze_flow(a)
    return a.finish()
