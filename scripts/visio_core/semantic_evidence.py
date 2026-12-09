"""Conservative, local lexical evidence; no remote model or diagram references.

The vocabulary names broad functions, not customer-specific entities. A match
is an indication from supplied text, never a claim about processing order.
"""
from collections import Counter


VOCABULARY = {
    "repository": ("数据库", "数据集", "存储", "目录", "日志", "库", "database", "repository", "storage", "dataset", "log"),
    "buffer": ("队列", "queue"),
    "operations": ("监控", "告警", "审计", "运维", "monitor", "alert", "audit"),
    "processing": ("处理", "计算", "规则", "process", "compute", "rule"),
    "interface": ("接口", "门户", "客户端", "interface", "portal", "client"),
    "reporting": ("报表", "统计", "report", "statistics"),
}


def _texts(item):
    return [(name, str(item[name])) for name in ("text", "name", "description", "type", "role")
            if isinstance(item.get(name), str) and item[name]]


def classify(item):
    evidence = []
    for field, text in _texts(item):
        lower = text.lower()
        for category, words in VOCABULARY.items():
            for word in words:
                if word.lower() in lower:
                    evidence.append({"category": category, "field": field, "token": word, "text": text})
    categories = sorted({row["category"] for row in evidence})
    return {"functionalCategory": categories or ["UNKNOWN"], "processingStage": "UNKNOWN",
            "primaryFunction": "UNKNOWN" if len(categories) != 1 else categories[0],
            "relatedFunctions": categories, "confidence": "INDICATIVE_UNCALIBRATED" if evidence else "UNKNOWN",
            "evidence": evidence, "unknownFields": ["processingStage"] + ([] if len(categories) == 1 else ["primaryFunction"])}


def profiles(original, layout):
    nodes = {n["id"]: classify(n) for n in original["nodes"]}
    edges = {e["id"]: classify(e) for e in original["edges"]}
    groups = {}
    for group in layout["groups"]:
        members = {n: nodes[n] for n in group["members"]}
        categories = Counter(c for p in members.values() for c in p["relatedFunctions"])
        groups[group["id"]] = {"groupPurpose": "UNKNOWN", "groupTitle": group.get("title", ""),
            "memberRoles": members, "processingStages": ["UNKNOWN"],
            "functionalClusters": {c: [n for n, p in members.items() if c in p["relatedFunctions"]] for c in sorted(categories)},
            "inferredOrganization": "UNRESOLVED", "confidence": "UNCALIBRATED"}
    return {"nodes": nodes, "edges": edges, "groups": groups}
