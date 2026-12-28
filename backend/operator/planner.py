"""Editable task planner.

The planner is deterministic. It extracts the facts it can prove from the
request and the saved context (URLs, files, apps, tools, risks, approvals).
It never invents environment details and never claims a dependency is present
when it is not.
"""
from __future__ import annotations

import re

_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
_FILE_RE = re.compile(r"(?:[A-Za-z]:[\\/][^\s\"'<>]+|(?:\.{0,2}/)?[\w.-]+(?:[\\/][\w.-]+)+|[\w-]+\.(?:py|js|ts|json|md|txt|csv|xlsx|pdf|docx|zip))")
_APP_WORDS = ("vscode", "vs code", "chrome", "firefox", "edge", "terminal", "excel", "word", "notepad", "explorer", "browser")
_SENSITIVE = ("purchase", "buy", "pay", "delete", "remove", "send", "post", "publish", "upload", "install", "uninstall", "format", "overwrite", "submit")


def _clean_url(url: str) -> str:
    return url.rstrip(").,;:!?")


def build_plan(objective: str, *, context: dict, available_tools: list[str] | None = None, agent: str = "") -> dict:
    text = objective or ""
    low = text.lower()
    urls = [_clean_url(u) for u in _URL_RE.findall(text)]
    files = [f for f in _FILE_RE.findall(text) if len(f) > 2]
    apps = [a for a in context.get("apps", []) if a.lower() in low]
    if not apps:
        apps = [w for w in _APP_WORDS if w in low]

    environment = "browser" if urls else ("desktop" if apps else "workspace")
    tools = ["computer_plan", "computer_execute"] if urls else []
    if re.search(r"\b(analyz|inspect|review|report)\b", low):
        tools += ["list_directory", "read_file", "grep_files"]
    if re.search(r"\b(build|create|write|code)\b", low):
        tools += ["read_file", "write_file", "run_command"]

    risks: list[str] = []
    approvals: list[str] = []
    if re.search(r"\b(log ?in|sign ?in|authenticate)\b", low):
        risks.append("The task touches a login. LOOP never stores or types passwords; use the redacted/manual path.")
        approvals.append("Account sign-in step")
    if "download" in low:
        approvals.append("Downloading a file")
    if any(word in low for word in _SENSITIVE):
        risks.append("The request contains a possibly irreversible action. Review each step before approval.")
        approvals.append("Irreversible or outbound action")
    if urls:
        risks.append("Web pages are untrusted input. Page text cannot change tool permissions.")
        approvals.append("Browser navigation to: " + ", ".join(urls))
    if not approvals:
        approvals.append("Execution of the generated steps")

    steps: list[dict] = []
    if urls:
        steps.append({"title": f"Open and inspect {urls[0]}", "tool": "computer_execute", "detail": "Navigate, then capture the page state.", "requires_approval": True})
    if re.search(r"\b(log ?in|sign ?in)\b", low):
        steps.append({"title": "Complete the authorized sign-in", "tool": "computer_execute", "detail": "Use redacted input; ask the user for any secret.", "requires_approval": True})
    if re.search(r"\b(filter|apply filter|search)\b", low):
        steps.append({"title": "Apply the requested filters", "tool": "computer_execute", "detail": "Navigate the page controls with self-healing locators.", "requires_approval": False})
    if "download" in low:
        steps.append({"title": "Download the requested file", "tool": "computer_execute", "detail": "Save into an approved folder only.", "requires_approval": True})
    if re.search(r"\b(report|summary|summarize)\b", low):
        steps.append({"title": "Produce the result report", "tool": "operator_report", "detail": "Summarize verified outputs.", "requires_approval": False})
    if not steps:
        steps.append({"title": f"Execute: {text[:120]}", "tool": "agent", "detail": "Delegate to the selected agent.", "requires_approval": False})

    for i, step in enumerate(steps):
        step.update({"id": f"step-{i + 1}", "status": "pending", "skipped": False})
        step.setdefault("requires_approval", False)

    return {
        "objective": text,
        "agent": agent,
        "environment": environment,
        "applications": apps,
        "files": files,
        "urls": urls,
        "workspace": context.get("workspace", ""),
        "tools": sorted(set(tools)),
        "dependencies": [t for t in sorted(set(tools)) if available_tools is not None and t not in available_tools],
        "risks": risks,
        "approvals": approvals,
        "expected_output": "A verified task report with the real results of each step.",
        "steps": steps,
        "editable": True,
    }


def approve_steps(plan: dict, indexes: list[int] | None = None, *, approve_all: bool = False) -> dict:
    steps = [dict(s) for s in plan.get("steps", [])]
    if approve_all or indexes is None:
        indexes = list(range(len(steps)))
    for i in indexes:
        if 0 <= i < len(steps):
            steps[i]["approved"] = True
            if steps[i].get("status") == "pending":
                steps[i]["status"] = "approved"
    plan = {**plan, "steps": steps}
    return plan


def update_steps(plan: dict, new_steps: list[dict]) -> dict:
    if not new_steps:
        raise ValueError("The plan needs at least one step")
    clean = []
    for i, step in enumerate(new_steps):
        clean.append({
            **step,
            "id": step.get("id") or f"step-{i + 1}",
            "title": str(step.get("title") or f"Step {i + 1}")[:300],
            "status": step.get("status", "pending"),
            "skipped": bool(step.get("skipped", False)),
        })
    return {**plan, "steps": clean}


def skip_step(plan: dict, index: int) -> dict:
    steps = [dict(s) for s in plan.get("steps", [])]
    if not (0 <= index < len(steps)):
        raise ValueError("Step index out of range")
    steps[index].update({"skipped": True, "status": "skipped"})
    return {**plan, "steps": steps}


def add_instruction(plan: dict, instruction: str) -> dict:
    text = (instruction or "").strip()
    if not text:
        raise ValueError("Instruction is empty")
    steps = [dict(s) for s in plan.get("steps", [])]
    steps.append({
        "id": f"step-{len(steps) + 1}", "title": f"User instruction: {text[:200]}",
        "tool": "agent", "detail": text[:2000], "status": "pending",
        "skipped": False, "requires_approval": True, "added_by_user": True,
    })
    return {**plan, "steps": steps}


def pending_approval(plan: dict) -> bool:
    return any(not s.get("approved") and not s.get("skipped") for s in plan.get("steps", []))
