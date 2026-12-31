"""Bind explicit relations to validated business owners without rebuilding paths."""
from collections import defaultdict
from hashlib import sha256
import json

from .._flow_topology.contracts import Budget
from .contracts import Problem


class Resolver:
    def __init__(self, data, analysis, model):
        self.data, self.result = data, analysis
        self.budget = Budget(analysis, analysis.budget_limit)
        self.nodes = {n.node_id: n for n in data.nodes}
        self.edges = {e.connection_id: e for e in data.connections}
        self.owner = analysis.ownership
        self.index = {}
        self.members = {}
        self.rows = model["sequences"]
        self.sequences = {s["sequence_id"]: s for s in self.rows}
        self.next_id = defaultdict(int)
        self.used = {r["relation_id"] for r in analysis.relations}
        for sid, seq in self.sequences.items():
            self.members[sid] = {m["member_order"]: m["node_id"] for m in seq["members"]}
            self.index.update({n: i for i, n in self.members[sid].items()})

    def add(self, kind, row, path, **facts):
        cid = row.get("connection_id")
        rid = row.get("relation_id")
        if rid is None:
            if cid:
                rid = kind + "/connection/" + cid
            else:
                encoded = json.dumps(facts, sort_keys=True, ensure_ascii=False).encode("utf8")
                rid = kind + "/intent/" + sha256(encoded).hexdigest()
        if rid in self.used or (kind, cid) in self.used:
            raise Problem("DUPLICATE_RELATION", path, "关系编号或同类型连接重复", row=row)
        self.used.add(rid)
        if cid:
            self.used.add((kind, cid))
        record = dict(relation_id=rid, relation_kind=kind, connection_id=cid, status="RESOLVED",
                      source=row.get("source") or self.data.source or path.split("[")[0], **facts)
        self.result.flow_relations.append(record)
        if cid:
            roles = set(self.result.roles.get(cid, [])) - {"UNCLASSIFIED"}
            self.result.roles[cid] = sorted(roles | {kind})

    def empty(self):
        # Only a one-edge path is empty. Do not expand all edges crossing an owner boundary.
        direct = {}
        for rel in self.result.relations:
            for route in rel["paths"]:
                if route["length"] == 1:
                    for cid in route["connection_ids"]:
                        direct[cid] = rel
        pending = {}
        for i, row in enumerate(self.result.empty_branches):
            path = f"$.empty_branches[{i}]"
            for key, role in (("entry_id", "ENTRY"), ("target_id", "TARGET")):
                if not row.get(key):
                    raise Problem("EMPTY_SEQUENCE_MISSING_" + role, path+"."+key, "缺少空分支边界", row=row)
            cid = row.get("connection_id")
            edge = self.edges.get(cid)
            if not edge or (edge.source, edge.target) != (row["entry_id"], row["target_id"]):
                raise Problem("EMPTY_SEQUENCE_INVALID_BOUNDARY", path+".connection_id",
                              "空分支必须精确引用边界间原有的直接连接", row=row)
            if cid in pending:
                raise Problem("EMPTY_SEQUENCE_DUPLICATE_BRANCH", path+".connection_id",
                              "同一分支不能生成两个空序列", row=row)
            pending[cid] = row, path
        for cid, rel in direct.items():
            node = self.nodes[rel["fork_node_id"]]
            if node.attributes.get("node_type") == "DECISION":
                pending.setdefault(cid, (dict(connection_id=cid, entry_id=node.node_id,
                                              target_id=rel["merge_node_id"]), "$.nodes"))
        reserved = {row.get("sequence_id") for row, _ in pending.values()}
        for cid, (row, path) in sorted(pending.items()):
            self.budget.spend()
            a, b = row["entry_id"], row["target_id"]
            rel = direct.get(cid)
            if rel:
                parent, gap = rel["parent_sequence_id"], rel["insertion_point"]
            elif self.nodes[a].kind == "START" or self.nodes[b].kind == "END":
                parent = self.owner.get(a) or self.owner.get(b)
                gap = self.index.get(a, 0)
                if parent is None:
                    root = next((s for s in self.rows if a in s["start_ids"] and b in s["end_ids"]
                                 and not s["members"]), None)
                    if root is None:
                        raise Problem("EMPTY_SEQUENCE_INVALID_BOUNDARY", path, "缺少端点序列", row=row)
                    parent = root["sequence_id"]
            else:
                raise Problem("EMPTY_SEQUENCE_INVALID_BOUNDARY", path,
                              "普通直连须有对应的分叉、汇合路径证据", row=row)
            if row.get("parent_sequence_id") not in (None, parent):
                raise Problem("RELATION_OWNERSHIP_MISMATCH", path+".parent_sequence_id",
                              "空分支父级与路径证据冲突", row=row, candidates=[parent])
            sid = row.get("sequence_id")
            if sid is None:
                while True:
                    self.next_id[parent] += 1
                    sid = f"{parent}-{self.next_id[parent]}"
                    if sid not in self.sequences and sid not in reserved:
                        break
            if sid in self.sequences or sid.rpartition("-")[0] != parent:
                raise Problem("RELATION_OWNERSHIP_MISMATCH", path+".sequence_id",
                              "空序列编号已占用或与直接父级不符", row=row, candidates=[parent])
            seq = dict(sequence_id=sid, flow_id=self.data.flow_id, parent_sequence_id=parent,
                       members=[], insertion_point=gap, entry_id=a, target_id=b,
                       source=row.get("source") or self.data.source)
            if self.owner.get(a) == parent:
                seq["branch_source_id"] = a
            if self.owner.get(b) == parent:
                seq["merge_target_id"] = b
            self.add("EMPTY_SEQUENCE", row, path, sequence_id=sid, entry_id=a, target_id=b,
                     parent_sequence_id=parent, insertion_point=gap,
                     branch_relation_id=rel["relation_id"] if rel else None)
            self.rows.append(seq)
            self.sequences[sid] = seq

    def cross(self):
        for cid in sorted(self.data.cross_connection_ids):
            self.budget.spend()
            e = self.edges[cid]
            row = dict(connection_id=cid, source_node_id=e.source)
            a, b = self.owner.get(e.source), self.owner.get(e.target)
            if not a or not b:
                raise Problem("CROSS_SEQUENCE_ENDPOINT_UNKNOWN", "$.cross_connection_ids",
                              "跨序列跳转只支持普通业务端点", row=row)
            if a == b:
                raise Problem("CROSS_SEQUENCE_SAME_OWNER", "$.cross_connection_ids",
                              "显式跳转的两端属于同一序列", row=row, candidates=[a])
            self.add("CROSS_SEQUENCE", row, "$.cross_connection_ids", source_node_id=e.source,
                     target_node_id=e.target, source_sequence_id=a, target_sequence_id=b)

    def backtrack(self, row, path):
        self.budget.spend()
        src = row.get("source_node_id")
        dest = row.get("target_node_id")
        edge = self.edges.get(row.get("connection_id"))
        if src not in self.owner:
            raise Problem("BACKTRACK_SOURCE_UNKNOWN", path+".source_node_id",
                          "回退起点必须有普通成员归属", row=row)
        if edge:
            if edge.source != src or dest not in (None, edge.target):
                raise Problem("RELATION_CONNECTION_MISMATCH", path+".connection_id",
                              "原连接与回退端点不一致", row=row, candidates=[edge.target])
            dest = edge.target
        if dest is not None and dest not in self.owner:
            raise Problem("BACKTRACK_TARGET_MISMATCH", path+".target_node_id",
                          "回退目标必须有普通成员归属", row=row, node=dest)
        source_sid = self.owner[src]
        anchor = row.get("anchor_node_id")
        sid = row.get("target_sequence_id") or self.owner.get(dest) or self.owner.get(anchor) or source_sid
        if (row.get("source_sequence_id") not in (None, source_sid) or sid not in self.members
                or (dest is not None and self.owner[dest] != sid)
                or (anchor is not None and self.owner.get(anchor) != sid)):
            raise Problem("RELATION_OWNERSHIP_MISMATCH", path, "声明的序列与实际成员归属冲突",
                          row=row, candidates=[source_sid, self.owner.get(dest) or sid])
        steps = row.get("steps_back")
        order = self.members[sid]
        if sid == source_sid:
            if anchor is not None and anchor != src:
                raise Problem("BACKTRACK_TARGET_MISMATCH", path+".anchor_node_id",
                              "同一序列的计算起点必须是源节点", row=row, candidates=[src])
            anchor = src
        if steps is not None and steps >= len(order):
            raise Problem("BACKTRACK_RANGE_EXCEEDED", path+".steps_back",
                          "回退步数超出目标序列", row=row, candidates=list(order.values()))
        if (steps is not None and not anchor) or (steps is None and dest is None):
            possible = [n for i,n in order.items() if i + (steps or 0) <= len(order)
                        and (anchor is None or i < self.index[anchor])]
            raise Problem("AMBIGUOUS_BACKTRACK_TARGET", path+".target_node_id",
                          "需明确目标或提供目标序列上的计算起点和步数", row=row,
                          candidates=possible, partial=True)
        if anchor is not None:
            if steps is None:
                steps = self.index[anchor] - self.index[dest]
                if steps <= 0:
                    raise Problem("BACKTRACK_TARGET_MISMATCH", path+".target_node_id",
                                  "目标必须在逻辑起点之前", row=row)
            expected = order.get(self.index[anchor] - steps)
            if not expected:
                raise Problem("BACKTRACK_RANGE_EXCEEDED", path+".steps_back",
                              "回退越过序列首个普通成员", row=row)
            if dest is not None and dest != expected:
                raise Problem("BACKTRACK_TARGET_MISMATCH", path+".target_node_id",
                              "显式目标与回退步数不一致", row=row, candidates=[expected])
            dest = expected
        self.add("BACKTRACK", row, path, source_node_id=src, target_node_id=dest,
                 source_sequence_id=source_sid, target_sequence_id=sid,
                 steps_back=steps, anchor_node_id=anchor,
                 basis="member_order" if anchor else "explicit_target")
