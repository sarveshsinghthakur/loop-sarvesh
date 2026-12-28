"""Natural-language schedule understanding.

Turns requests like "remind me to check my emails every morning at 9" into a
structured schedule. Timezone aware, deterministic and offline (no model call),
so an ambiguous request always gets a reviewable preview before it is saved.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Words that mean the scheduled action changes something outside LOOP.
SENSITIVE_WORDS = (
    "send", "post", "publish", "delete", "remove", "move", "rename",
    "upload", "commit", "push", "write to", "modify", "edit the file",
)

ACTION_RULES = (
    ("scan", ("scan", "malware", "virus", "security check")),
    ("report", ("report", "summary", "summarise", "summarize", "digest")),
    ("workflow", ("workflow",)),
)


@dataclass
class ScheduleParse:
    text: str
    schedule: dict | None
    kind: str = "reminder"
    name: str = ""
    timezone: str = "UTC"
    needs_confirmation: bool = False
    reason: str = ""
    sensitive: bool = False
    when_text: str = ""
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "schedule": self.schedule,
            "kind": self.kind,
            "name": self.name,
            "timezone": self.timezone,
            "needs_confirmation": self.needs_confirmation,
            "reason": self.reason,
            "sensitive": self.sensitive,
            "when_text": self.when_text or describe(self.schedule),
            "notes": self.notes,
        }


def _tz(name: str | None):
    if not name:
        return timezone.utc, "UTC"
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name), name
    except Exception:  # noqa: BLE001 - missing tzdata on some Windows installs
        return timezone.utc, "UTC"


def _extract_time(text: str) -> tuple[int, int] | None:
    """Find an explicit clock time. Returns (hour, minute) or None."""
    # 9:30 am / 09:30 / 9am / 9 am
    m = re.search(r"\b(?:at\s+|@\s*)?(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)\b", text)
    if m:
        hour = int(m.group(1)) % 12
        minute = int(m.group(2) or 0)
        if "p" in m.group(3):
            hour += 12
        return hour, minute
    m = re.search(r"\b(?:at\s+|@\s*)(\d{1,2}):(\d{2})\b", text)
    if m:
        return int(m.group(1)) % 24, int(m.group(2)) % 60
    m = re.search(r"\b(?:at\s+|@\s*)(\d{1,2})\b", text)
    if m:
        hour = int(m.group(1))
        if 0 <= hour <= 23:
            return hour, 0
    return None


def _default_kind(text: str) -> str:
    low = text.lower()
    for kind, words in ACTION_RULES:
        if any(w in low for w in words):
            return kind
    return "reminder"


def _clean_name(text: str) -> str:
    name = re.sub(
        r"^(please\s+)?(remind me to|remind me|remember to|schedule|set up|create)\s+",
        "", text.strip(), flags=re.I,
    )
    name = re.sub(r"\s+(every|each|daily|weekly|monthly|on)\s+.*$", "", name, flags=re.I)
    name = name.strip(" .,;:")
    if not name:
        name = text.strip()[:80]
    return name[:120]


def parse_schedule(text: str, *, now: datetime | None = None, timezone_name: str = "UTC") -> ScheduleParse:
    """Parse a natural-language scheduling request."""
    raw = (text or "").strip()
    low = raw.lower()
    tzinfo, tz_name = _tz(timezone_name)
    now_utc = now or datetime.now(timezone.utc)
    local_now = now_utc.astimezone(tzinfo)
    result = ScheduleParse(text=raw, schedule=None, timezone=tz_name)
    result.kind = _default_kind(raw)
    result.name = _clean_name(raw)
    result.sensitive = any(w in low for w in SENSITIVE_WORDS)
    if result.sensitive:
        result.notes.append("This action changes something outside LOOP, so it needs approval.")

    explicit_time = _extract_time(low)

    # ---- intervals: every 30 minutes / every 2 hours ---------------------
    m = re.search(r"\bevery\s+(\d+)\s*(minute|min|hour|hr)s?\b", low)
    if m:
        value = max(1, int(m.group(1)))
        minutes = value if m.group(2).startswith("min") else value * 60
        result.schedule = {"type": "interval", "minutes": minutes}
        return result
    if re.search(r"\bevery\s+(minute|hour)\b", low):
        minutes = 60 if "hour" in low else 1
        result.schedule = {"type": "interval", "minutes": minutes}
        return result

    # ---- one-off: in N minutes / hours -----------------------------------
    m = re.search(r"\bin\s+(\d+)\s*(minute|min|hour|hr|day)s?\b", low)
    if m:
        value = int(m.group(1))
        unit = m.group(2)
        delta = timedelta(minutes=value) if unit.startswith("min") else timedelta(hours=value) if unit.startswith("hour") or unit.startswith("hr") else timedelta(days=value)
        at = (local_now + delta).replace(second=0, microsecond=0)
        result.schedule = {"type": "once", "at": at.isoformat(), "tz": tz_name}
        return result

    # ---- monthly ----------------------------------------------------------
    if re.search(r"\b(monthly|every month|each month)\b", low):
        day_match = re.search(r"\b(?:on\s+the|day|on)\s+(\d{1,2})(?:st|nd|rd|th)?\b", low)
        day = int(day_match.group(1)) if day_match else 1
        day = min(28, max(1, day))
        hour, minute = explicit_time or (9, 0)
        result.schedule = {"type": "monthly", "day": day, "hour": hour, "minute": minute}
        return result

    # ---- weekly -----------------------------------------------------------
    weekdays = sorted({idx for name, idx in WEEKDAYS.items() if re.search(rf"\b{name}\b", low)})
    if weekdays or re.search(r"\b(weekly|every week|each week)\b", low):
        hour, minute = explicit_time or (9, 0)
        if not weekdays:
            result.schedule = {"type": "weekly", "weekdays": [0], "hour": hour, "minute": minute}
            result.needs_confirmation = True
            result.reason = "No weekday was named; Monday at 09:00 was assumed."
            return result
        result.schedule = {"type": "weekly", "weekdays": weekdays, "hour": hour, "minute": minute}
        return result

    # ---- daily ------------------------------------------------------------
    daily_word = re.search(r"\b(every day|each day|daily|every morning|every evening|every night|every noon|every afternoon)\b", low)
    if daily_word:
        hour, minute = explicit_time or (9, 0)
        if not explicit_time:
            phrase = daily_word.group(1)
            hour = {"every morning": 8, "every afternoon": 14, "every evening": 18, "every night": 21, "every noon": 12}.get(phrase, 9)
        result.schedule = {"type": "daily", "hour": hour, "minute": minute}
        return result

    # ---- one-off: today / tomorrow / explicit date -----------------------
    date_value = None
    if "tomorrow" in low:
        date_value = (local_now + timedelta(days=1)).date()
    elif "today" in low or "tonight" in low:
        date_value = local_now.date()
    else:
        m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", low)
        if m:
            try:
                date_value = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).date()
            except ValueError:
                date_value = None
    if date_value is not None:
        hour, minute = explicit_time or ((21, 0) if "tonight" in low else (9, 0))
        at = datetime(date_value.year, date_value.month, date_value.day, hour, minute, tzinfo=tzinfo)
        result.schedule = {"type": "once", "at": at.isoformat(), "tz": tz_name}
        if at <= local_now:
            result.needs_confirmation = True
            result.reason = "The requested time is in the past."
        return result

    if explicit_time:
        # "at 9" on its own: assume the next occurrence today or tomorrow.
        hour, minute = explicit_time
        at = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if at <= local_now:
            at += timedelta(days=1)
        result.schedule = {"type": "once", "at": at.isoformat(), "tz": tz_name}
        result.needs_confirmation = True
        result.reason = "No repeat pattern was given; a single run was assumed."
        return result

    # Nothing recognizable: propose one run tomorrow at 09:00 so the preview can
    # be confirmed explicitly instead of guessing silently.
    at = (local_now + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
    result.schedule = {"type": "once", "at": at.isoformat(), "tz": tz_name}
    result.needs_confirmation = True
    result.reason = "No date or time was found; tomorrow at 09:00 was assumed."
    return result


def describe(schedule: dict | None) -> str:
    if not schedule:
        return "not scheduled"
    kind = schedule.get("type")
    if kind == "once":
        return f"once at {schedule.get('at', '')}"
    if kind == "interval":
        minutes = int(schedule.get("minutes", 60))
        if minutes % 60 == 0 and minutes >= 60:
            hours = minutes // 60
            return f"every {hours} hour(s)"
        return f"every {minutes} minute(s)"
    if kind == "daily":
        return f"daily at {int(schedule.get('hour', 9)):02d}:{int(schedule.get('minute', 0)):02d}"
    if kind == "weekly":
        days = schedule.get("weekdays")
        if days is None and "weekday" in schedule:
            days = [schedule["weekday"]]
        names = ", ".join(WEEKDAY_NAMES[int(d) % 7] for d in (days or [0]))
        return f"weekly on {names} at {int(schedule.get('hour', 9)):02d}:{int(schedule.get('minute', 0)):02d}"
    if kind == "monthly":
        return f"monthly on day {int(schedule.get('day', 1))} at {int(schedule.get('hour', 9)):02d}:{int(schedule.get('minute', 0)):02d}"
    return str(schedule)


def compute_next(schedule: dict, now: datetime, timezone_name: str = "UTC", last_run: datetime | None = None) -> datetime:
    """Return the next UTC run time after ``now`` (aware datetime)."""
    s = schedule or {}
    tzinfo, _ = _tz(s.get("tz") or timezone_name)
    now = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
    local = now.astimezone(tzinfo)
    kind = s.get("type", "interval")

    if kind == "once":
        try:
            at = datetime.fromisoformat(str(s.get("at")))
        except ValueError:
            return now + timedelta(minutes=1)
        if at.tzinfo is None:
            at = at.replace(tzinfo=tzinfo)
        return at.astimezone(timezone.utc)

    if kind == "interval":
        minutes = max(1, int(s.get("minutes", 60)))
        return now + timedelta(minutes=minutes)

    if kind == "daily":
        hour, minute = int(s.get("hour", 9)), int(s.get("minute", 0))
        nxt = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if nxt <= local:
            nxt += timedelta(days=1)
        return nxt.astimezone(timezone.utc)

    if kind == "weekly":
        hour, minute = int(s.get("hour", 9)), int(s.get("minute", 0))
        days = s.get("weekdays")
        if days is None:
            days = [s.get("weekday", 0)]
        days = sorted({int(d) % 7 for d in days}) or [0]
        best = None
        for offset in range(0, 8):
            candidate = (local + timedelta(days=offset)).replace(hour=hour, minute=minute, second=0, microsecond=0)
            if candidate.weekday() in days and candidate > local:
                best = candidate
                break
        best = best or local + timedelta(days=7)
        return best.astimezone(timezone.utc)

    if kind == "monthly":
        hour, minute = int(s.get("hour", 9)), int(s.get("minute", 0))
        day = min(28, max(1, int(s.get("day", 1))))
        year, month = local.year, local.month
        for _ in range(0, 13):
            candidate = local.replace(year=year, month=month, day=day, hour=hour, minute=minute, second=0, microsecond=0)
            if candidate > local:
                return candidate.astimezone(timezone.utc)
            month += 1
            if month > 12:
                month, year = 1, year + 1
        return local.astimezone(timezone.utc) + timedelta(days=28)

    return now + timedelta(hours=1)
