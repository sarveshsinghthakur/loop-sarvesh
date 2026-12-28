"""Node-graph automation builder.

Graphs are validated data. Compilation produces a normal LOOP workflow, so the
existing workflow runner owns execution, logging and approvals. There is no
second execution engine.
"""
from __future__ import annotations

import re

NODE_TYPES = (
    "trigger", "schedule", "browser", "desktop", "file", "ai", "condition",
    "loop", "wait", "wait_event", "approval", "notification", "report", "end",
)
_MAX_LOOP = 20


def validate_graph(graph: dict) -> dict:
    nodes = graph.get("nodes")
    edges = graph.get("edges") or []
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("A graph needs at least one node")
    ids: set[str] = set()
    kinds: list[str] = []
    for node in nodes:
        if not isinstance(node, dict) or not node.get("id"):
            raise ValueError("Every node needs an id")
        if node["id"] in ids:
            raise ValueError(f"Duplicate node id: {node['id']}")
        ids.add(node["id"])
        if node.get("type") not in NODE_TYPES:
            raise ValueError(f"Node {node['id']}: unknown type '{node.get('type')}'")
        kinds.append(node["type"])
    triggers = [n for n in nodes if n["type"] in ("trigger", "schedule")]
    if len(triggers) != 1:
        raise ValueError("A graph needs exactly one trigger or schedule node")
    clean_edges = []
    for edge in edges:
        src, dst = edge.get("from"), edge.get("to")
        if src not in ids or dst not in ids:
            raise ValueError("Every edge must connect existing nodes")
        clean_edges.append({"from": src, "to": dst})
    incoming: dict[str, int] = {}
    for edge in clean_edges:
        incoming[edge["to"]] = incoming.get(edge["to"], 0) + 1
    for node in nodes:
        if node["type"] not in ("trigger", "schedule") and incoming.get(node["id"], 0) == 0:
            raise ValueError(f"Node {node['id']} is not connected to the trigger")
    # Cycle check (depth-first).
    adj: dict[str, list[str]] = {nid: [] for nid in ids}
    for edge in clean_edges:
        adj[edge["from"]].append(edge["to"])
    visiting: set[str] = set()
    done: set[str] = set()

    def walk(nid: str):
        if nid in visiting:
            raise ValueError("A graph cannot contain a cycle")
        if nid in done:
            return
        visiting.add(nid)
        for nxt in adj[nid]:
            walk(nxt)
        visiting.discard(nid)
        done.add(nid)

    for nid in ids:
        walk(nid)
    return {"nodes": nodes, "edges": clean_edges}


def _ordered(graph: dict) -> list[dict]:
    by_id = {n["id"]: n for n in graph["nodes"]}
    trigger = next(n for n in graph["nodes"] if n["type"] in ("trigger", "schedule"))
    adj = {nid: [] for nid in by_id}
    for edge in graph["edges"]:
        adj[edge["from"]].append(edge["to"])
    order, seen = [], set()

    def walk(nid: str):
        if nid in seen:
            return
        seen.add(nid)
        order.append(by_id[nid])
        for nxt in adj[nid]:
            walk(nxt)

    walk(trigger["id"])
    return order


def compile_graph(graph: dict, *, name: str = "", description: str = "") -> dict:
    graph = validate_graph(graph)
    trigger: dict = {"type": "manual"}
    steps: list[dict] = []
    for node in _ordered(graph):
        cfg = node.get("config") or {}
        kind = node["type"]
        if kind == "schedule":
            schedule = cfg.get("schedule") or {"type": "daily", "time": cfg.get("time", "09:00")}
            trigger = {"type": "schedule", "schedule": schedule, "timezone": cfg.get("timezone", "UTC")}
            continue
        if kind == "trigger":
            trigger = {"type": "manual", **({"tags": cfg.get("tags", [])} if cfg.get("tags") else {})}
            continue
        if kind == "browser":
            steps.append({"type": "browser", "actions": cfg.get("actions") or ([{"type": "navigate", "target": cfg["url"]}] if cfg.get("url") else [])})
        elif kind == "desktop":
            steps.append({"type": "desktop", "target": cfg.get("target", ""), "approved": bool(cfg.get("approved", False))})
        elif kind == "file":
            steps.append({"type": "file_review", "path": cfg.get("path", ""), "action": cfg.get("action", "review")})
        elif kind == "ai":
            steps.append({"type": "agent", "prompt": cfg.get("prompt", "")})
        elif kind == "condition":
            steps.append({"type": "condition", "contains": cfg.get("contains", "")})
        elif kind == "approval":
            steps.append({"type": "approval", "message": cfg.get("message", "Approve this step")})
        elif kind == "notification":
            steps.append({"type": "notify", "title": cfg.get("title", "Workflow notification"), "body": cfg.get("body", ""), "level": cfg.get("level", "info")})
        elif kind == "report":
            steps.append({"type": "output", "label": cfg.get("label", "report")})
        elif kind in ("wait", "wait_event"):
            steps.append({"type": "wait", "seconds": min(float(cfg.get("seconds", 5)), 300)})
        elif kind == "loop":
            limit = int(cfg.get("limit", 1))
            if not 1 <= limit <= _MAX_LOOP:
                raise ValueError(f"Loop limit must be 1..{_MAX_LOOP}")
            body = cfg.get("steps") or []
            if not isinstance(body, list):
                raise ValueError("Loop steps must be a list")
            steps.extend(body * limit)
        elif kind == "end":
            continue
    if not steps:
        raise ValueError("The graph compiles to an empty workflow")
    return {
        "name": name or "Graph workflow",
        "description": description or "Generated by the automation builder",
        "trigger": trigger,
        "steps": steps,
    }


def from_text(text: str, *, context: dict | None = None) -> dict:
    """Deterministic natural-language to graph conversion for common requests."""
    low = (text or "").lower()
    context = context or {}
    nodes: list[dict] = []
    edges: list[dict] = []

    def add(node_id: str, kind: str, config: dict | None = None):
        nodes.append({"id": node_id, "type": kind, "config": config or {}})
        if len(nodes) > 1:
            edges.append({"from": nodes[-2]["id"], "to": node_id})
        return node_id

    if re.search(r"\b(every day|daily|each day|every morning)\b", low):
        time_match = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", low)
        hour = 9
        if time_match:
            hour = int(time_match.group(1))
            if time_match.group(3) == "pm" and hour < 12:
                hour += 12
        add("trigger", "schedule", {"time": f"{hour:02d}:00", "timezone": context.get("timezone", "UTC")})
    else:
        add("trigger", "trigger", {})

    url_match = re.search(r"https?://[^\s\"'<>]+", text or "")
    if url_match or re.search(r"\b(website|site|page)\b", low):
        add("check", "browser", {"url": url_match.group(0) if url_match else ""})
    if re.search(r"\b(if (it )?fails?|when (it )?fails?|not available|unavailable|down)\b", low):
        add("failure", "condition", {"contains": "failed"})
    file_match = re.search(r"([A-Za-z]:[\\/][^\s\"'<>]+|(?:\.{0,2}/)?[\w.-]+(?:[\\/][\w.-]+)+)", text or "")
    if re.search(r"\b(file|folder|project|analy[sz]e)\b", low) and file_match:
        add("files", "file", {"path": file_match.group(0), "action": "review"})
    if re.search(r"\b(report|summary)\b", low):
        add("report", "report", {"label": "report"})
    if re.search(r"\b(notify|notification|tell me|alert)\b", low):
        add("notify", "notification", {"title": "Automation update"})
    add("end", "end", {})
    name = (text or "Automation").strip().split(".")[0][:80]
    graph = {"nodes": nodes, "edges": edges}
    validate_graph(graph)
    return {"name": name or "Automation", "graph": graph}
