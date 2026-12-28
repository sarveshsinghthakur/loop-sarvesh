"""LangGraph orchestration for LOOP's re-checking work loop.

The agent is a small state machine built with LangGraph::

    START -> plan --(tool calls)--> act --> verify --(not done)--> plan
               |                             |
               +--(final answer)--> verify --+--(done / approval / limit)--> END

- ``plan``   asks the model for the next step (streamed when a token callback
             is supplied) and records any tool calls it wants to make.
- ``act``    executes those tool calls through the shared ``ToolRegistry``,
             keeping the existing approval gate, vision re-injection and
             persistence.
- ``verify`` re-checks the work: it stops for approval when a tool needs it,
             routes the agent back to fix failed tool calls (non-zero exit
             codes, path/permission errors, ...) and — in work-loop mode —
             asks a completion judge whether the user's request is actually
             finished. Anything short of "done" routes back to ``plan`` with a
             short note about what remains, up to ``max_iterations`` model
             turns and ``max_rechecks`` completion checks.

Everything still flows through the AgentEngine's tools and approval gating;
this module only changes *how* the loop is orchestrated.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, Callable, TypedDict

from langgraph.graph import END, START, StateGraph

from backend.core.errors import ApprovalRequired, LoopError
from backend.core.logging import get_logger
from backend.core.media import format_model_content

log = get_logger("agent.graph")

MAX_ITERATIONS_TEXT = "I reached the maximum number of reasoning steps. Here's what I have so far."

VERIFIER_PROMPT = """You are the completion checker for LOOP, an autonomous coding agent working inside a workspace.
Decide whether the agent has actually finished the user's request, judging from the conversation and tool steps.
Rules:
- Answer DONE only if the requested result exists and was verified (files written, command succeeded, answer given).
- If the agent only promised to do something, skipped a step, or something failed and was not fixed, answer CONTINUE with one short sentence saying what remains.
- Never invent new requirements.
Reply with exactly one line: "DONE" or "CONTINUE: <what remains>"."""


class LoopState(TypedDict, total=False):
    """Graph state. Lists are replaced (not mutated) by each node."""

    messages: list[dict]
    iteration: int
    tool_calls: list[dict]
    final: str
    status: str
    error: str
    proposal: list[dict]
    pending_approval: list[dict]
    pending_images: list[dict]
    failures: list[str]
    tools_run: bool
    needs_check: bool
    awaiting_model: bool
    rechecks: int
    steps: list[str]
    next: str


@dataclass
class RunContext:
    """Per-run configuration shared by the graph nodes."""

    engine: Any
    conv_id: str
    agent: str
    provider_id: str | None
    model: str | None
    used_model: str
    api_format: str
    approved_set: set[tuple]
    granted: set[str]
    openai_tools: list[dict] | None
    on_token: Callable | None = None
    on_tool_event: Callable | None = None
    loop_mode: bool = True
    max_iterations: int = 12
    max_rechecks: int = 3
    user_request: str = ""


def _route(state: LoopState) -> str:
    return state.get("next") or "end"


def _parse_call(call: dict) -> tuple[str, dict, str]:
    fn = call.get("function") or {}
    name = fn.get("name", "")
    raw_args = fn.get("arguments", "{}")
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
    except json.JSONDecodeError:
        args = {}
    if not isinstance(args, dict):
        args = {}
    return name, args, str(call.get("id") or name)


def _failure_reason(name: str, result: Any) -> str:
    """Return a short description when a tool call failed, else ''."""
    if not isinstance(result, dict):
        return ""
    if result.get("status") == "awaiting_approval":
        return ""
    if result.get("error"):
        return f"{name} failed: {str(result['error'])[:300]}"
    if result.get("timed_out"):
        return f"{name} timed out: {str(result.get('stderr') or '')[:200]}".rstrip(": ")
    if result.get("ok") is False:
        code = result.get("exit_code")
        detail = result.get("stderr") or result.get("stdout") or result.get("message") or "failed"
        where = f" (exit code {code})" if code not in (None, "") else ""
        return f"{name} failed{where}: {str(detail).strip()[:300]}"
    return ""


# ── nodes ────────────────────────────────────────────────────────────────────

async def _plan_node(ctx: RunContext, state: LoopState) -> dict:
    """Ask the model for the next step; stream tokens to the UI if requested."""
    engine = ctx.engine
    messages = list(state.get("messages") or [])
    iteration = int(state.get("iteration") or 0) + 1
    try:
        if ctx.on_token is not None:
            text, tool_calls = await engine._stream_turn(ctx.provider_id, ctx.model, messages, ctx.on_token, tools=ctx.openai_tools)
        else:
            result = await engine.providers.chat(ctx.provider_id, ctx.model, messages, tools=ctx.openai_tools)
            text, tool_calls = result.text or "", list(result.tool_calls or [])
    except Exception as exc:  # noqa: BLE001 - provider/network errors become a friendly turn
        err = f"I couldn't reach the AI model: {exc}"
        engine._save_message(ctx.conv_id, "assistant", err, ctx.used_model, ctx.agent)
        return {
            "iteration": iteration,
            "status": "error",
            "error": err,
            "final": err,
            "tool_calls": [],
            "next": "end",
        }

    text = text or ""
    assistant_msg: dict = {"role": "assistant", "content": text}
    if tool_calls:
        assistant_msg["tool_calls"] = tool_calls
    messages.append(assistant_msg)
    engine._save_message(ctx.conv_id, "assistant", text, ctx.used_model, ctx.agent, tool_calls)

    return {
        "messages": messages,
        "iteration": iteration,
        "tool_calls": tool_calls,
        "final": text,
        "needs_check": not tool_calls,
        "next": "act" if tool_calls else "verify",
    }


async def _exec_single_tool(ctx: RunContext, name: str, args: dict, call_id: str, spec: Any, is_approved: bool) -> tuple[Any, bool, dict | None]:
    """Execute one authorized tool call and return (result, executed_flag, approval_item)."""
    engine = ctx.engine
    call_perms = set(ctx.granted)
    if is_approved:
        call_perms |= set(spec.permissions)
    try:
        tool_result = await engine.tools.execute(
            name, args,
            granted_permissions=call_perms,
            approved=is_approved,
            autonomous=engine.settings.autonomous_mode,
        )
        if isinstance(tool_result, (list, dict)):
            tool_result = json.loads(json.dumps(tool_result, default=str))
        return tool_result, True, None
    except ApprovalRequired:
        approval = {"tool": name, "args": args, "description": spec.description, "modifies_external": spec.modifies_external}
        return {"status": "awaiting_approval", "message": f"Tool '{name}' requires your approval."}, False, approval
    except LoopError as exc:
        return {"error": str(exc)}, False, None


async def _act_node(ctx: RunContext, state: LoopState) -> dict:
    """Execute the tool calls proposed by the latest model turn.

    Independent read-only calls run concurrently via ``asyncio.gather``;
    mutating or approval-gated calls run sequentially for deterministic safety.
    """
    engine = ctx.engine
    messages = list(state.get("messages") or [])
    tool_calls = list(state.get("tool_calls") or [])
    steps = list(state.get("steps") or [])
    pending_approval: list[dict] = []
    pending_images: list[dict] = []
    failures: list[str] = []
    executed = 0

    parsed: list[tuple[str, dict, str, Any, bool, bool]] = []
    for call in tool_calls:
        name, args, call_id = _parse_call(call)
        if name == "memory_store" and isinstance(args, dict) and not args.get("source_thread"):
            args["source_thread"] = ctx.conv_id
        spec = engine.tools.get(name)
        key = (name, json.dumps(args, sort_keys=True))
        is_approved = key in ctx.approved_set
        needs_approval = bool(spec is not None and (spec.requires_approval or spec.modifies_external) and not is_approved and not engine.settings.autonomous_mode)
        parsed.append((name, args, call_id, spec, is_approved, needs_approval))

    # Execute independent read-only calls concurrently when there are 2+.
    parallel_indices = [
        i for i, (name, _args, _cid, spec, _appr, needs_appr) in enumerate(parsed)
        if spec is not None and not needs_appr and not spec.requires_approval and not spec.modifies_external and name != "memory_store"
    ]
    precomputed: dict[int, tuple[Any, bool, dict | None]] = {}
    if len(parallel_indices) >= 2:
        for i in parallel_indices:
            name, args, _cid, _spec, _appr, _needs = parsed[i]
            if ctx.on_tool_event:
                ctx.on_tool_event({"tool": name, "args": args, "phase": "start"})
        coros = [
            _exec_single_tool(ctx, parsed[i][0], parsed[i][1], parsed[i][2], parsed[i][3], parsed[i][4])
            for i in parallel_indices
        ]
        results = await asyncio.gather(*coros)
        for i, res in zip(parallel_indices, results):
            precomputed[i] = res

    for i, (name, args, call_id, spec, is_approved, needs_approval) in enumerate(parsed):
        tool_result: Any = {"error": f"Unknown tool: {name}"}
        tool_result_for_model: Any = tool_result
        if spec is not None:
            if i not in precomputed and ctx.on_tool_event:
                ctx.on_tool_event({"tool": name, "args": args, "phase": "start"})
            if needs_approval:
                # Surface the approval gate BEFORE permission checks, so a user
                # can authorize a write/send tool through explicit approval.
                pending_approval.append({"tool": name, "args": args, "description": spec.description, "modifies_external": spec.modifies_external})
                tool_result = {"status": "awaiting_approval", "message": f"Tool '{name}' requires your approval."}
            elif i in precomputed:
                tool_result, did_exec, approval = precomputed[i]
                if did_exec:
                    executed += 1
                if approval:
                    pending_approval.append(approval)
            else:
                tool_result, did_exec, approval = await _exec_single_tool(ctx, name, args, call_id, spec, is_approved)
                if did_exec:
                    executed += 1
                if approval:
                    pending_approval.append(approval)
            if ctx.on_tool_event:
                ctx.on_tool_event({
                    "tool": name,
                    "args": args,
                    "phase": "done",
                    "result_ok": "error" not in (tool_result if isinstance(tool_result, dict) else {}),
                })
            # A vision tool (e.g. read_file on an image) carries base64 the model
            # must see as an image block, not as text.
            for img in engine._vision_images(tool_result):
                pending_images.append(img)
            tool_result_for_model = engine._strip_tool_block(tool_result)

        reason = _failure_reason(name, tool_result_for_model)
        if reason:
            failures.append(reason)
        brief_args = json.dumps(args, default=str)
        if len(brief_args) > 180:
            brief_args = brief_args[:180] + "…"
        steps.append(f"{name}({brief_args}) → {'FAILED: ' + reason if reason else 'ok'}")

        with engine.db.session() as s:
            from backend.database.models import ToolInvocation

            stored = tool_result_for_model if isinstance(tool_result_for_model, dict) else {"value": tool_result_for_model}
            s.add(ToolInvocation(
                conversation_id=ctx.conv_id,
                tool=name,
                args=args,
                result=stored,
                status="awaiting_approval" if (isinstance(tool_result_for_model, dict) and tool_result_for_model.get("status") == "awaiting_approval") else "ok",
            ))
        messages.append({"role": "tool", "tool_call_id": call_id, "content": json.dumps(tool_result_for_model, default=str)})

    if pending_images:
        # Tool roles cannot carry images on the wire, so feed them back as a
        # user turn with native image parts for vision providers.
        names = [i.get("name", "") for i in pending_images if i.get("name")]
        label = ", ".join(dict.fromkeys(n for n in names if n)) or "the file"
        note = f"Image content returned by the tool for {label} — inspect it visually."
        messages.append({
            "role": "user",
            "content": format_model_content(note, pending_images, ctx.api_format),
        })

    return {
        "messages": messages,
        "tool_calls": [],
        "pending_approval": pending_approval,
        "pending_images": pending_images,
        "failures": failures,
        "steps": steps,
        "tools_run": bool(state.get("tools_run")) or executed > 0,
        "awaiting_model": executed > 0,
        "next": "verify",
    }


async def _completion_check(ctx: RunContext, state: LoopState) -> tuple[bool, str]:
    """Ask a judge model whether the user's request is actually finished."""
    steps = state.get("steps") or []
    final = state.get("final") or ""
    step_text = "\n".join(f"- {s}" for s in steps[-30:]) or "- (no tools were used)"
    messages = [
        {"role": "system", "content": VERIFIER_PROMPT},
        {
            "role": "user",
            "content": (
                f"User request:\n{ctx.user_request[:4000]}\n\n"
                f"Tool steps executed in this run:\n{step_text}\n\n"
                f"Agent's latest answer:\n{final[:6000]}\n\n"
                "Is the work done? Reply with one line: DONE or CONTINUE: <what remains>."
            ),
        },
    ]
    try:
        result = await ctx.engine.providers.chat(
            ctx.provider_id, ctx.model, messages, temperature=0.0, max_tokens=160
        )
    except Exception as exc:  # noqa: BLE001 - a failed check must never block the answer
        log.warning("completion check failed: %s", exc)
        return True, ""
    text = (result.text or "").strip()
    upper = text.upper()
    if upper.startswith("DONE"):
        return True, ""
    if upper.startswith("CONTINUE"):
        reason = text.split(":", 1)[1].strip() if ":" in text else "the task is not finished"
        return False, reason or "the task is not finished"
    # Unexpected reply: fail open so we never loop forever on a confused judge.
    log.debug("completion check returned non-standard verdict: %r", text[:120])
    return True, ""


async def _verify_node(ctx: RunContext, state: LoopState) -> dict:
    """Re-check the work: approval gate, failed steps, completion judge."""
    engine = ctx.engine

    pending = list(state.get("pending_approval") or [])
    if pending:
        proposal_text = (
            "I need your approval before proceeding:\n\n"
            + "\n".join(f"- **{p['tool']}** — {p['description']}" for p in pending)
        )
        engine._save_message(ctx.conv_id, "assistant", proposal_text, ctx.used_model, ctx.agent)
        return {
            "status": "awaiting_approval",
            "final": proposal_text,
            "proposal": pending,
            "pending_approval": [],
            "next": "end",
        }

    messages = list(state.get("messages") or [])
    iteration = int(state.get("iteration") or 0)
    final = state.get("final") or ""
    failures = list(state.get("failures") or [])

    if failures:
        if iteration < ctx.max_iterations:
            note = (
                "Re-check: the previous step did not succeed:\n"
                + "\n".join(f"- {f}" for f in failures)
                + "\nInspect the result, fix the problem and try again. Do not claim success until it actually works."
            )
            messages.append({"role": "user", "content": note})
            return {"messages": messages, "failures": [], "needs_check": False, "awaiting_model": False, "next": "plan", "status": "running"}
        engine._save_message(ctx.conv_id, "assistant", MAX_ITERATIONS_TEXT, ctx.used_model, ctx.agent)
        return {"status": "done", "final": MAX_ITERATIONS_TEXT, "failures": [], "next": "end"}

    # Tools just ran: let the model read their results and decide the next step.
    if state.get("awaiting_model"):
        if iteration < ctx.max_iterations:
            return {"awaiting_model": False, "status": "running", "next": "plan"}
        engine._save_message(ctx.conv_id, "assistant", MAX_ITERATIONS_TEXT, ctx.used_model, ctx.agent)
        return {"status": "done", "final": MAX_ITERATIONS_TEXT, "awaiting_model": False, "next": "end"}

    needs_check = bool(state.get("needs_check"))
    rechecks = int(state.get("rechecks") or 0)
    can_recheck = (
        ctx.loop_mode
        and bool(state.get("tools_run"))
        and needs_check
        and iteration < ctx.max_iterations
        and rechecks < ctx.max_rechecks
    )
    if can_recheck:
        done, reason = await _completion_check(ctx, state)
        if done:
            return {"status": "done", "rechecks": rechecks + 1, "needs_check": False, "next": "end"}
        nudge = (
            f"Completion check — the task is not finished yet: {reason}\n"
            "Continue working on it (use tools as needed), verify the result, and only then give your final answer."
        )
        messages.append({"role": "user", "content": nudge})
        return {
            "messages": messages,
            "rechecks": rechecks + 1,
            "needs_check": False,
            "status": "running",
            "next": "plan",
        }

    return {"status": "done", "next": "end"}


# ── public API ───────────────────────────────────────────────────────────────

def build_agent_graph(ctx: RunContext):
    """Compile the plan → act → verify graph for one run."""
    async def plan(state: LoopState) -> dict:
        return await _plan_node(ctx, state)

    async def act(state: LoopState) -> dict:
        return await _act_node(ctx, state)

    async def verify(state: LoopState) -> dict:
        return await _verify_node(ctx, state)

    graph = StateGraph(LoopState)
    graph.add_node("plan", plan)
    graph.add_node("act", act)
    graph.add_node("verify", verify)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", _route, {"act": "act", "verify": "verify", "end": END})
    graph.add_edge("act", "verify")
    graph.add_conditional_edges("verify", _route, {"plan": "plan", "end": END})
    return graph.compile()


async def run_agent_graph(ctx: RunContext, messages: list[dict]) -> LoopState:
    """Run the graph to completion and return the final state."""
    app = build_agent_graph(ctx)
    recursion_limit = ctx.max_iterations * 3 + ctx.max_rechecks * 3 + 12
    initial: LoopState = {
        "messages": list(messages),
        "iteration": 0,
        "tool_calls": [],
        "final": "",
        "status": "running",
        "pending_approval": [],
        "pending_images": [],
        "failures": [],
        "tools_run": False,
        "needs_check": False,
        "awaiting_model": False,
        "rechecks": 0,
        "steps": [],
        "next": "",
    }
    return await app.ainvoke(initial, config={"recursion_limit": recursion_limit})
