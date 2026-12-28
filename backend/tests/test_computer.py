"""Computer-use adapter tests: planner, allowlist, approval gate, emergency stop."""
from __future__ import annotations

import pytest

from backend.computer.adapter import ComputerAction, PlaywrightAdapter, coerce_action
from backend.core.errors import ApprovalRequired, LoopError, NotConfigured


@pytest.fixture
def adapter(services):
    return PlaywrightAdapter(services.db, services.settings)


async def test_disabled_by_default(adapter):
    assert adapter.enabled is False
    with pytest.raises(NotConfigured):
        await adapter.execute([ComputerAction("navigate", target="https://example.com")])


def test_adapter_reads_saved_permissions(services):
    """A new process must pick up `/computer on <domain>` from the saved record."""
    from backend.computer.permissions import save_permissions

    save_permissions(services.db, {"enabled": True, "urls": ["example.com"]})
    fresh = PlaywrightAdapter(services.db, services.settings)
    assert fresh.enabled is True
    assert fresh.allowlist == {"example.com"}

    save_permissions(services.db, {"enabled": True, "urls": []})
    no_urls = PlaywrightAdapter(services.db, services.settings)
    assert no_urls.enabled is True

    save_permissions(services.db, {"enabled": False})
    off = PlaywrightAdapter(services.db, services.settings)
    assert off.enabled is False


def test_coerce_action_accepts_model_aliases():
    nav = coerce_action({"type": "navigate", "url": "https://example.com"})
    assert nav.type == "navigate" and nav.target == "https://example.com"

    typed = coerce_action({"action": "type", "selector": "#q", "text": "hello"})
    assert typed.type == "type" and typed.target == "#q" and typed.value == "hello"

    press = coerce_action({"type": "press", "key": "Enter"})
    assert press.value == "Enter"

    inferred = coerce_action({"selector": "#go"})
    assert inferred.type == "click" and inferred.target == "#go"

    wait = coerce_action({"type": "wait", "seconds": 2})
    assert wait.value == "2"

    shot = coerce_action({"type": "screenshot", "description": "Capture"})
    assert shot.type == "screenshot" and shot.description == "Capture"


def test_coerce_action_rejects_bad_input():
    with pytest.raises(LoopError) as ei:
        coerce_action({"description": "do something"})  # no type and nothing to infer it from
    assert ei.value.code == "invalid_action"
    with pytest.raises(LoopError):
        coerce_action("navigate")


async def test_computer_execute_tool_accepts_url_key(services, monkeypatch):
    """The reported bug: {"type": "navigate", "url": ...} must not raise TypeError."""
    seen: list[ComputerAction] = []

    async def fake_execute(actions, *, approved=False):
        seen.extend(actions)
        return [{"action": a.type, "ok": True} for a in actions]

    monkeypatch.setattr(services.computer, "execute", fake_execute)
    out = await services.tools.execute(
        "computer_execute",
        {"actions": [
            {"type": "navigate", "url": "https://example.com"},
            {"type": "type", "target": "#q", "text": "hi"},
        ]},
        granted_permissions={"filesystem.write"},
        approved=True,
    )
    assert [a.type for a in seen] == ["navigate", "type"]
    assert seen[0].target == "https://example.com"
    assert seen[1].value == "hi"
    assert out["results"][0]["ok"] is True


async def test_planner_extracts_url_and_screenshot(adapter):
    actions = await adapter.plan("Open https://example.com/docs and take a screenshot")
    types = [a.type for a in actions]
    assert types[0] == "navigate"
    assert actions[0].target == "https://example.com/docs"
    assert "screenshot" in types


async def test_planner_extracts_selectors_and_text(adapter):
    actions = await adapter.plan(
        'Go to https://example.com, click "#accept", type "hello" into "input[name=q]", press "Enter", scroll down 400, wait 2, screenshot'
    )
    kinds = [a.type for a in actions]
    assert kinds.count("navigate") == 1
    click = next(a for a in actions if a.type == "click")
    assert click.target == "#accept"
    typ = next(a for a in actions if a.type == "type")
    assert typ.target == "input[name=q]" and typ.value == "hello"
    press = next(a for a in actions if a.type == "press")
    assert press.value == "Enter"
    scroll = next(a for a in actions if a.type == "scroll")
    assert scroll.value == "400"
    wait = next(a for a in actions if a.type == "wait")
    assert float(wait.value) == 2.0
    assert kinds[-1] == "screenshot"


async def test_planner_caps_wait(adapter):
    actions = await adapter.plan("wait 999")
    wait = next(a for a in actions if a.type == "wait")
    assert float(wait.value) <= 30.0


async def test_navigation_allows_public_url_without_allowlist(adapter):
    adapter.enable([])
    # Ordinary navigation must not require a preconfigured domain.
    adapter._check(ComputerAction("navigate", target="https://evil.test/"))


async def test_host_helper_allows_subdomain_and_rejects_prefix_trick(adapter):
    adapter.enable(["example.com"])
    assert adapter._host_allowed("https://docs.example.com/page") is True
    assert adapter._host_allowed("https://example.com.evil.test/") is False


async def test_host_helper_accepts_url_prefix(adapter):
    adapter.enable(["https://example.com/docs"])
    assert adapter._host_allowed("https://example.com/docs/intro") is True
    assert adapter._host_allowed("https://example.com/other") is False


async def test_non_navigate_does_not_require_allowlisted_page(adapter):
    adapter.enable([])
    # Ordinary page interaction is gated by approval/sensitive-action rules, not by a domain list.
    adapter._check(ComputerAction("click", target="#x"), current_url="https://bank.evil.test/")


async def test_emergency_stop_blocks_everything(adapter):
    adapter.enable(["example.com"])
    adapter.emergency_stop()
    assert adapter.enabled is False
    with pytest.raises(NotConfigured):
        adapter._check(ComputerAction("navigate", target="https://example.com/"))


async def test_reauth_clears_emergency_stop(adapter):
    adapter.enable(["example.com"])
    adapter.emergency_stop()
    adapter.enable(["example.com"])
    adapter._check(ComputerAction("navigate", target="https://example.com/"))


async def test_sensitive_action_requires_approval(adapter, monkeypatch):
    """Pre-flight approval check must fire before a browser is launched."""
    adapter.enable(["example.com"])
    # Pretend Playwright + Chromium are available so we reach the approval gate.
    monkeypatch.setattr(adapter, "available", lambda: (True, ""))
    with pytest.raises(ApprovalRequired):
        await adapter.execute([ComputerAction("click", target="#buy", sensitive=True, description="Buy item")], approved=False)


async def test_unsupported_action_rejected(adapter):
    adapter.enable(["example.com"])
    with pytest.raises(LoopError) as ei:
        adapter._check(ComputerAction("launch_missiles"))
    assert ei.value.code == "unsupported_action"


async def test_available_reports_playwright_and_chromium(adapter):
    ok, reason = adapter.available()
    if not ok:
        # Message must name the exact command to fix it.
        assert "playwright" in reason.lower()
    else:
        assert reason == ""


def test_audit_log_written(services, adapter):
    adapter.enable(["example.com"])
    from sqlalchemy import select

    from backend.database.models import AuditLog

    with services.db.session() as s:
        rows = s.execute(select(AuditLog).where(AuditLog.actor == "computer")).scalars().all()
    assert any(r.action == "enable" for r in rows)
