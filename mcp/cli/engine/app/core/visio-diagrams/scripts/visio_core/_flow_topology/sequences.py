"""Turn confirmed regions into F1.1 declarations without adding graph edges."""
from collections import Counter
from .._flow_sequence import FlowError, FlowModel, VERSION


class Builder:
    def __init__(self, graph, plans):
        self.graph, self.plans = graph, plans
        self.rows = {}
        self.owners = {}
        self.serial = Counter()

    def new(self, parent=None, gap=None):
        self.serial[parent] += 1
        sid = f"{parent}-{self.serial[parent]}" if parent else f"L{self.serial[parent]}"
        self.rows[sid] = dict(sequence_id=sid, flow_id=self.graph.data.flow_id, members=[],
                              parent_sequence_id=parent, insertion_point=gap,
                              source=self.graph.data.source, start_ids=[], end_ids=[])
        return sid

    def span(self, sid, node, stop):
        """Walk a half-open region. A shared boundary is registered by its caller."""
        row = self.rows[sid]
        while node != stop:
            self.graph.budget.spend()
            if node in self.owners:
                raise FlowError("DUPLICATE_SEQUENCE_OWNERSHIP", "$.connections",
                                "结构路径在未声明的汇合处重叠，需明确跨序列连接", sid, node)
            self.owners[node] = sid
            kind = self.graph.kind[node]
            if kind == "BUSINESS":
                row["members"].append(dict(node_id=node, member_order=len(row["members"]) + 1))
            else:
                row[kind.lower() + "_ids"].append(node)
            successors = self.graph.after[node]
            if len(successors) < 2:
                node = successors[0] if successors else None
                continue
            plan = self.plans[node]
            self.branches(plan, sid, len(row["members"]))
            if plan.chosen is not None:
                self.span(sid, plan.chosen, plan.merge)
            node = plan.merge

    def branch_span(self, sid, plan, group):
        """Write the winning prefix once, then attach siblings just before their merge."""
        nested = plan.nested.get(tuple(group))
        if nested is None:
            first = group[0]
        else:
            if nested.chosen is not None:
                winner = next(part for part in nested.groups if nested.chosen in part)
                self.branch_span(sid, nested, winner)
            self.branches(nested, sid, len(self.rows[sid]["members"]))
            first = nested.merge
        self.span(sid, first, plan.merge)

    def branches(self, plan, parent, gap):
        rec = plan.record
        rec.update(parent_sequence_id=parent, insertion_point=gap)
        for group in plan.groups:
            if plan.merge in group or plan.chosen in group:
                continue
            child = self.new(parent, gap)
            rec["child_sequence_ids"].append(child)
            self.branch_span(child, plan, group)

    def build(self, existing):
        g, r = self.graph, self.graph.result
        for root in g.roots:
            self.span(self.new(), root, None)
        # Only direct-parent references are legal on F1.1 Sequence. Keep distant origins on the relation.
        for rel in r.relations:
            parent = rel["parent_sequence_id"]
            for child in rel["child_sequence_ids"]:
                for field, node in (("branch_source_id", rel["fork_node_id"]),
                                    ("merge_target_id", rel["merge_node_id"])):
                    if self.owners.get(node) == parent:
                        self.rows[child][field] = node
        g.budget.spend(len(g.kind) + len(g.data.connections))
        model = FlowModel.from_dict(dict(model_version=VERSION, flow_id=g.data.flow_id,
                                         nodes=r.nodes, connections=r.connections,
                                         sequences=list(self.rows.values())))
        if existing is not None:
            model = reconcile(existing, model, r)
        owners = {m.node_id: seq.sequence_id for seq in model.sequences for m in seq.members}
        for i, edge in enumerate(g.data.connections):
            if edge.connection_id in g.cross and (edge.source not in owners or edge.target not in owners or
                                                  owners[edge.source] == owners[edge.target]):
                raise FlowError("INVALID_CROSS_EDGE", f"$.connections[{i}]",
                                "标注的跨序列边必须连接两个不同序列中的业务节点", node_id=edge.source)
        r.ownership = owners
        r.model = model


def reconcile(existing, generated, result):
    """Accept an equivalent authored hierarchy with its original numbering and metadata."""
    mapping = {None: None}
    for seq in generated.sequences:
        if not seq.members:
            raise FlowError("EXISTING_SEQUENCE_CONFLICT", "$.sequences", "无法核对无普通成员的生成序列")
        current = existing.memberships(seq.members[0].node_id)[0]
        mapping[seq.sequence_id] = current.sequence_id
        if (current.members != seq.members
                or current.start_ids != seq.start_ids or current.end_ids != seq.end_ids or current.parent_sequence_id != mapping[seq.parent_sequence_id]
                or (current.insertion_point is not None and current.insertion_point != seq.insertion_point)
                or (current.branch_source_id is not None and current.branch_source_id != seq.branch_source_id)
                or (current.merge_target_id is not None and current.merge_target_id != seq.merge_target_id)):
            raise FlowError("EXISTING_SEQUENCE_CONFLICT", "$.sequences", "已有序列与结构推导不一致，保留原模型",
                            current.sequence_id)
    for relation in result.relations:
        relation["parent_sequence_id"] = mapping[relation["parent_sequence_id"]]
        relation["child_sequence_ids"] = [mapping[s] for s in relation["child_sequence_ids"]]
    return existing


def classify(graph, plans):
    r = graph.result
    roles = {cid: set(values) - {"UNCLASSIFIED"} for cid, values in r.roles.items()}
    for rel in r.relations:
        for cid in rel["branch_path_connection_ids"]:
            roles[cid].add("BRANCH_PATH")
        for src in graph.before[rel["merge_node_id"]]:
            for cid in graph.ids[src, rel["merge_node_id"]]:
                if "BRANCH_PATH" in roles[cid]:
                    roles[cid].add("MERGE_INCOMING")
        chosen = rel["continuation"]
        if chosen is None:
            continue
        evidence = next(p for p in rel["paths"] if p["successor"] == chosen)
        allowed = set(evidence["connection_ids"])
        links = list(graph.ids[rel["fork_node_id"], chosen])
        while chosen != rel["merge_node_id"]:
            candidates = [v for v in graph.after[chosen] if graph.ids[chosen, v][0] in allowed]
            if len(candidates) == 1:
                successor = candidates[0]
            elif chosen in plans and plans[chosen].record["continuation"] in candidates:
                successor = plans[chosen].record["continuation"]
            else:
                # Never select an arbitrary route across a nested equal-length region.
                rel["diagnostics"].append("AMBIGUOUS_CONTINUATION")
                r.issue("AMBIGUOUS_CONTINUATION", "嵌套区域存在多条等长延续，已保留候选路径",
                        chosen, path="$.hints", candidates=candidates)
                links.clear()
                break
            links.extend(graph.ids[chosen, successor])
            chosen = successor
        rel["selected_continuation_connection_ids"] = links
    consecutive = set()
    if r.model is not None:
        for seq in r.model.sequences:
            ids = [*seq.start_ids, *(m.node_id for m in seq.members), *seq.end_ids]
            consecutive.update(zip(ids, ids[1:]))
    for i, e in enumerate(graph.data.connections):
        cid, a, b = e.connection_id, e.source, e.target
        if cid not in graph.cross and (a, b) in consecutive:
            roles[cid].add("SEQUENCE_CONTINUATION")
        if cid in graph.cross or (a in r.ownership and b in r.ownership and r.ownership[a] != r.ownership[b]):
            roles[cid].add("CROSS_SEQUENCE")
            r.issue("CROSS_SEQUENCE_EDGE", "跨序列连接保留原端点和归属", a, connection=cid,
                    sequence=r.ownership.get(a), path=f"$.connections[{i}]", candidates=[b], severity="INFO")
        r.roles[cid] = sorted(roles[cid]) or ["UNCLASSIFIED"]
