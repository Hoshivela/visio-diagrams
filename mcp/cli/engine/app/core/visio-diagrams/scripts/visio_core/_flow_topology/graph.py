"""Directed adjacency, cycle boundary and nearest mandatory successors."""
from collections import defaultdict, deque
from .contracts import FlowError


def components(outgoing, incoming):
    """Kosaraju with explicit DFS stacks. Include parallel edges only once per endpoint pair."""
    seen, order = set(), []
    for root in outgoing:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(outgoing[root]))]
        while stack:
            node, it = stack[-1]
            target = next(it, None)
            if target is None:
                order.append(node)
                stack.pop()
            elif target not in seen:
                seen.add(target)
                stack.append((target, iter(outgoing[target])))
    seen.clear()
    for root in reversed(order):
        if root in seen:
            continue
        region, stack = [], [root]
        seen.add(root)
        while stack:
            node = stack.pop()
            region.append(node)
            for parent in incoming[node]:
                if parent not in seen:
                    stack.append(parent)
                    seen.add(parent)
        if len(region) > 1 or root in outgoing[root]:
            yield sorted(region)


class Graph:
    def __init__(self, data, result, budget):
        self.data, self.result, self.budget = data, result, budget
        self.kind = {node.node_id: node.kind for node in data.nodes}
        self.hints = {h.fork_id: h for h in data.hints}
        self.confirmed = {}
        self.cross = set(data.cross_connection_ids)
        self.ids = defaultdict(list)
        self.after = {n: set() for n in sorted(self.kind)}
        self.before = {n: set() for n in self.after}
        all_out = {n: set() for n in self.after}
        all_in = {n: set() for n in self.after}
        for e in data.connections:
            a, b = e.source, e.target
            all_out[a].add(b)
            all_in[b].add(a)
            if e.connection_id in self.cross:
                continue
            self.ids[a, b].append(e.connection_id)
            self.after[a].add(b)
            self.before[b].add(a)
        for ids in self.ids.values():
            ids.sort()
        self.after = {n: sorted(v) for n, v in self.after.items()}
        self.before = {n: sorted(v) for n, v in self.before.items()}
        self.roots = [n for n in self.after if not self.before[n]]
        # Indexing and recording the candidate inventory precede cancellable analysis.
        for adj, table, code in ((self.after, result.forks, "FORK_CANDIDATE"),
                                 (self.before, result.merges, "MERGE_CANDIDATE")):
            for n, targets in adj.items():
                if len(targets) > 1:
                    table[n] = "CANDIDATE"
                    result.issue(code, "按不同邻接节点计数，仅为结构候选", n,
                                 path="$.connections", candidates=targets, severity="INFO")
        result.pending = list(result.forks)
        budget.spend(len(self.kind) + len(data.connections))
        # Cross links are excluded only from derivation, never from cycle detection.
        result.cycles = sorted(components(all_out, all_in))
        if result.cycles:
            component = {n: i for i, region in enumerate(result.cycles) for n in region}
            for region in result.cycles:
                result.issue("CYCLE_DEFERRED_TO_F4", "DEFERRED_TO_F4，保留循环区域，不展开闭环",
                             region[0], path="$.connections", candidates=region)
            for e in data.connections:
                if e.source in component and component[e.source] == component.get(e.target):
                    result.roles[e.connection_id] = ["DEFERRED_CYCLE"]
            return
        self.order = []
        degree = {n: len(self.before[n]) for n in self.after}
        queue = deque(self.roots)
        while queue:
            n = queue.popleft()
            self.order.append(n)
            for v in self.after[n]:
                degree[v] -= 1
                if not degree[v]:
                    queue.append(v)
        self.rank = {n: i for i, n in enumerate(self.order)}
        # Independent structural roots cannot both own a shared suffix.
        origin = {}
        for n in self.order:
            parents = {origin[p] for p in self.before[n]}
            if not parents:
                origin[n] = n
            elif len(parents) == 1:
                origin[n] = next(iter(parents))
            else:
                origin[n] = None
                if None not in parents:
                    result.issue("AMBIGUOUS_MERGE", "独立入口共享后继，需先声明跨序列边或澄清汇合",
                                 n, path="$.connections", candidates=sorted(parents))
        self._segments()
        self._validate_intent()

    def _segments(self):
        for n in self.order:
            if len(self.before[n]) == 1 and len(self.after[self.before[n][0]]) == 1:
                continue
            segment = [n]
            while len(self.after[n]) == 1:
                nxt = self.after[n][0]
                if len(self.before[nxt]) != 1:
                    break
                segment.append(nxt)
                n = nxt
            if len(segment) > 1:
                self.result.linear_segments.append(segment)

    def _validate_intent(self):
        for i, h in enumerate(self.data.hints):
            if h.fork_id not in self.result.forks:
                raise FlowError("INVALID_BRANCH_HINT", f"$.hints[{i}].fork_id",
                                "显式分叉必须有至少两个不同的结构后继", node_id=h.fork_id)
            if h.continuation is not None and h.continuation not in self.after[h.fork_id]:
                raise FlowError("INVALID_BRANCH_HINT", f"$.hints[{i}].continuation",
                                "延续意图必须指向直接结构后继", node_id=h.fork_id)
        if self.data.entries:
            for i, n in enumerate(self.data.entries):
                if self.before[n]:
                    raise FlowError("INVALID_ENTRY", f"$.entries[{i}]", "声明入口仍有结构前驱", node_id=n)
            reachable = self.walk(self.data.entries)
            missing = sorted(set(self.kind) - reachable)
            if missing:
                self.result.issue("UNREACHABLE", "声明入口无法覆盖这些节点", missing[0],
                                  path="$.entries", candidates=missing)
        for n, kind in self.kind.items():
            if (kind == "START" and (self.before[n] or len(self.after[n]) > 1) or
                    kind == "END" and (self.after[n] or len(self.before[n]) > 1)):
                self.result.issue("MULTI_TERMINAL_BRANCH_DEFERRED", "特殊端点不能充当普通分叉或汇合",
                                  n, path="$.nodes", candidates=self.before[n] + self.after[n])

    def walk(self, entries, stop=None):
        seen = set()
        stack = list(entries)
        while stack:
            n = stack.pop()
            if n == stop or n in seen:
                continue
            self.budget.spend(1 + len(self.after[n]))
            seen.add(n)
            stack.extend(self.after[n])
        return seen

    def build_postdominators(self):
        # None stands for a common virtual exit. It never becomes a node or a connection.
        self.post = {}
        for n in reversed(self.order):
            self.post[n] = self.common(self.after[n])

    def common(self, starts):
        if not starts:
            return None
        a = starts[0]
        for b in starts[1:]:
            while a != b:
                self.budget.spend()
                if a is None or b is None:
                    return None
                if self.rank[a] < self.rank[b]:
                    a = self.post[a]
                else:
                    b = self.post[b]
        return a

    def groups(self, starts, merge):
        """Partition by the last mandatory vertex before merge. No path enumeration."""
        buckets = defaultdict(list)
        for v in starts:
            step = v
            while step != merge and self.post[step] != merge:
                self.budget.spend()
                step = self.post[step]
            buckets[step].append(v)
        # Canonical naming only. This order is never used to resolve continuation ties.
        return sorted(buckets.values(), key=lambda group: (-len(group), sorted(group)))
