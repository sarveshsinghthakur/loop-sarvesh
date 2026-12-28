"""Scheduling agent tests: parsing, timezones, persistence, approval, retries."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from backend.scheduling.nl import compute_next, parse_schedule


def test_parse_daily_morning():
    parsed = parse_schedule("Remind me to check my emails every morning at 9")
    assert parsed.schedule == {"type": "daily", "hour": 9, "minute": 0}
    assert parsed.kind == "reminder"
    assert parsed.needs_confirmation is False
    # reading email is not a sensitive action; sending is
    assert parsed.sensitive is False
    assert parse_schedule("send the weekly report every Friday at 9").sensitive is True


def test_parse_interval_and_weekly():
    assert parse_schedule("check the API every 30 minutes").schedule == {"type": "interval", "minutes": 30}
    weekly = parse_schedule("send me a weekly project summary every Friday at 4pm")
    assert weekly.schedule["type"] == "weekly"
    assert weekly.schedule["weekdays"] == [4]
    assert weekly.schedule["hour"] == 16


def test_parse_monthly_and_once():
    assert parse_schedule("generate a report monthly on the 5th at 8").schedule == {
        "type": "monthly", "day": 5, "hour": 8, "minute": 0,
    }
    once = parse_schedule("in 2 hours ping the server")
    assert once.schedule["type"] == "once"


def test_ambiguous_request_needs_confirmation():
    parsed = parse_schedule("remind me to stretch")
    # a fallback time is proposed, but only saved after explicit confirmation
    assert parsed.schedule["type"] == "once"
    assert parsed.needs_confirmation is True
    assert "tomorrow at 09:00" in parsed.reason


def test_compute_next_timezone():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    # 09:00 in Kolkata (UTC+5:30) is 03:30 UTC
    nxt = compute_next({"type": "daily", "hour": 9, "minute": 0}, now, "Asia/Kolkata")
    assert nxt.tzinfo is not None
    assert nxt.hour == 3 and nxt.minute == 30
    assert nxt.day == 2


def test_create_confirm_and_approval(services):
    preview = services.schedules.create("remind me to stretch")
    assert preview["created"] is False and preview["needs_confirmation"] is True

    created = services.schedules.create("remind me to stretch", confirm=True)
    assert created["created"] is True
    task = created["task"]
    assert task["enabled"] is True

    sensitive = services.schedules.create("send an email summary every Friday at 9", confirm=True)
    assert sensitive["created"] is True
    assert sensitive["task"]["requires_approval"] is True
    assert sensitive["task"]["enabled"] is False

    approved = services.schedules.approve(sensitive["task"]["id"], True)
    assert approved["enabled"] is True


def test_pause_resume_delete(services):
    task = services.schedules.create("check the API every 15 minutes", confirm=True)["task"]
    paused = services.schedules.pause(task["id"])
    assert paused["paused"] is True and paused["next_run"] is None
    resumed = services.schedules.resume(task["id"])
    assert resumed["enabled"] is True and resumed["next_run"]
    assert services.schedules.delete(task["id"]) is True
    assert services.schedules.get(task["id"]) is None


def test_run_now_records_history(services):
    task = services.schedules.create("remind me to drink water every hour", confirm=True)["task"]
    result = asyncio.run(services.schedules.run_now(task["id"]))
    assert result["ok"] is True
    runs = services.schedules.history(task["id"])
    assert runs and runs[0]["status"] == "done"
    assert "Reminder" in runs[0]["output"]


def test_slash_commands_share_the_service(services):
    from backend.commands import execute_command

    async def run(text):
        return await execute_command(services, text, surface="cli")

    created = asyncio.run(run("/schedule remind me to check email every morning at 8"))
    assert created["ok"] is True
    assert "Scheduled" in created["output"]
    listed = asyncio.run(run("/tasks list"))
    assert "Scheduled tasks" in listed["output"]
    themes = asyncio.run(run("/theme list"))
    assert "dracula" in themes["output"]
    agents = asyncio.run(run("/agent list"))
    assert "coding" in agents["output"]
    voice = asyncio.run(run("/voice status"))
    assert "Voice (" in voice["output"]
    assert "TTS model" in voice["output"]
    images = asyncio.run(run("/image config"))
    assert "Image provider" in images["output"]
    flows = asyncio.run(run("/workflow list"))
    assert flows["ok"] is True


def test_tick_runs_due_tasks(services):
    from datetime import timedelta

    task = services.schedules.create("remind me to stand every hour", confirm=True)["task"]
    services.schedules.update(task["id"], schedule={"type": "interval", "minutes": 60})
    # force the task to be due now
    from backend.database.models import ScheduleTask

    with services.db.session() as s:
        row = s.get(ScheduleTask, task["id"])
        row.next_run = datetime.now(timezone.utc) - timedelta(minutes=1)
    due = asyncio.run(services.schedules.tick())
    assert due >= 1
    asyncio.run(asyncio.sleep(0.2))
    assert services.schedules.history(task["id"])
