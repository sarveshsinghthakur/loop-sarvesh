"""Browser intelligence: page audits, sessions, tabs and screenshot diffs.

Uses the same Playwright install as the computer-use adapter. Ordinary
navigation is allowed for any public http(s) URL; sensitive actions still
require explicit approval.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from backend.core.errors import LoopError, NotConfigured

_AUDIT_JS = """
() => {
  const q = (s) => Array.from(document.querySelectorAll(s));
  const imgs = q('img').map((img) => ({src: img.currentSrc || img.src, alt: img.getAttribute('alt') || '', broken: !img.complete || img.naturalWidth === 0}));
  const links = q('a[href]').map((a) => ({href: a.href, text: (a.innerText || '').trim().slice(0, 80)}));
  const forms = q('form').map((f) => ({
    action: f.getAttribute('action') || '', method: (f.getAttribute('method') || 'get').toLowerCase(),
    fields: Array.from(f.querySelectorAll('input,select,textarea')).map((el) => ({name: el.getAttribute('name') || '', type: el.getAttribute('type') || el.tagName.toLowerCase(), required: !!el.required}))
  }));
  const headings = q('h1,h2,h3').map((h) => ({level: h.tagName.toLowerCase(), text: (h.innerText || '').trim().slice(0, 120)}));
  return {
    title: document.title,
    lang: document.documentElement.lang || '',
    text_length: (document.body ? document.body.innerText.length : 0),
    images: imgs, links, forms, headings,
    missing_alt: imgs.filter((i) => !i.alt).length,
    landmarks: q('main,nav,header,footer,aside').map((el) => el.tagName.toLowerCase()),
    buttons: q('button,[role=button]').length,
  };
}
"""


class BrowserIntelligence:
    def __init__(self, adapter):
        self.adapter = adapter
        self._sessions: dict[str, dict] = {}

    def _require(self) -> None:
        ok, reason = self.adapter.available()
        if not ok:
            raise NotConfigured(reason)
        if not self.adapter.enabled:
            self.adapter.sync_permissions()
        if not self.adapter.enabled:
            raise NotConfigured("Computer-use is disabled. Run `/computer on` first.")
        if self.adapter._emergency_stop:
            raise LoopError("Emergency stop is active.", code="emergency_stop")

    def _check(self, url: str) -> None:
        # No domain allowlist gate: any public http(s) URL may be opened.
        return None

    # ------------------------------------------------------------- sessions
    async def open_session(self, url: str = "") -> dict:
        self._require()
        if url:
            self._check(url)
        p = await self.adapter._pw_cls().start()
        browser = await p.chromium.launch(headless=True, args=["--no-sandbox"])
        context = await browser.new_context(viewport={"width": 1280, "height": 800})
        page = await context.new_page()
        if url:
            await page.goto(url, wait_until="domcontentloaded")
        session_id = uuid.uuid4().hex[:12]
        self._sessions[session_id] = {
            "playwright": p, "browser": browser, "context": context,
            "page": page, "tabs": [{"id": 0, "url": page.url, "title": await self._title(page)}],
            "active": 0, "created_at": datetime.now(timezone.utc).isoformat(),
            "history": [url] if url else [],
        }
        return self.describe(session_id)

    @staticmethod
    async def _title(page) -> str:
        try:
            return await page.title()
        except Exception:  # noqa: BLE001
            return ""

    def describe(self, session_id: str) -> dict:
        s = self._sessions.get(session_id)
        if not s:
            raise ValueError("Browser session not found")
        return {"id": session_id, "active": s["active"], "tabs": s["tabs"], "created_at": s["created_at"], "history": s["history"][-20:]}

    def list_sessions(self) -> list[dict]:
        return [{**self.describe(sid)} for sid in self._sessions]

    async def new_tab(self, session_id: str, url: str = "") -> dict:
        s = self._sessions.get(session_id)
        if not s:
            raise ValueError("Browser session not found")
        if url:
            self._check(url)
        page = await s["context"].new_page()
        if url:
            await page.goto(url, wait_until="domcontentloaded")
            s["history"].append(url)
        s["tabs"].append({"id": len(s["tabs"]), "url": page.url, "title": await self._title(page)})
        s["active"] = len(s["tabs"]) - 1
        return self.describe(session_id)

    async def switch_tab(self, session_id: str, tab_id: int) -> dict:
        s = self._sessions.get(session_id)
        if not s or not (0 <= tab_id < len(s["tabs"])):
            raise ValueError("Tab not found")
        pages = s["context"].pages
        if tab_id >= len(pages):
            raise ValueError("Tab page is gone")
        s["active"] = tab_id
        s["page"] = pages[tab_id]
        await s["page"].bring_to_front()
        return self.describe(session_id)

    async def close_session(self, session_id: str) -> bool:
        s = self._sessions.pop(session_id, None)
        if not s:
            return False
        try:
            await s["browser"].close()
            await s["playwright"].stop()
        except Exception:  # noqa: BLE001
            pass
        return True

    async def close_all(self) -> int:
        ids = list(self._sessions)
        for sid in ids:
            await self.close_session(sid)
        return len(ids)

    # -------------------------------------------------------------- audits
    async def audit(self, url: str, *, check_links: bool = True, screenshot: bool = True) -> dict:
        self._require()
        self._check(url)
        started = time.perf_counter()
        errors: list[str] = []
        failed: list[str] = []
        async with self.adapter._pw_cls() as p:
            browser = await p.chromium.launch(headless=True, args=["--no-sandbox"])
            page = await browser.new_page(viewport={"width": 1280, "height": 800})
            page.on("console", lambda msg: errors.append(f"{msg.type}: {msg.text[:300]}") if msg.type == "error" else None)
            page.on("requestfailed", lambda req: failed.append(f"{req.method} {req.url[:300]}: {(req.failure or 'failed')}"))
            try:
                response = await page.goto(url, wait_until="domcontentloaded")
                await page.wait_for_timeout(400)
                facts = await page.evaluate(_AUDIT_JS)
                load_ms = int((time.perf_counter() - started) * 1000)
                broken_links: list[dict] = []
                if check_links:
                    seen = set()
                    for link in facts.get("links", []):
                        href = link.get("href", "")
                        if not href.startswith("http") or href in seen:
                            continue
                        seen.add(href)
                        if len(seen) > 10:
                            break
                        try:
                            resp = await page.request.head(href, timeout=8000)
                            if resp.status >= 400:
                                broken_links.append({"href": href, "status": resp.status})
                        except Exception as exc:  # noqa: BLE001
                            broken_links.append({"href": href, "error": str(exc)[:120]})
                        await page.wait_for_timeout(20)
                shot_path = ""
                if screenshot:
                    self.adapter.settings.reports_dir.mkdir(parents=True, exist_ok=True)
                    shot_path = str(self.adapter.settings.reports_dir / f"audit_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}.png")
                    await page.screenshot(path=shot_path, full_page=True)
                return {
                    "url": url, "final_url": page.url,
                    "status": response.status if response else None,
                    "title": facts.get("title", ""),
                    "load_ms": load_ms,
                    "console_errors": errors[:50],
                    "failed_requests": failed[:50],
                    "images": {"total": len(facts.get("images", [])), "broken": [i for i in facts.get("images", []) if i.get("broken")], "missing_alt": facts.get("missing_alt", 0)},
                    "links": {"total": len(facts.get("links", [])), "broken": broken_links},
                    "forms": facts.get("forms", []),
                    "accessibility": {"headings": facts.get("headings", []), "landmarks": facts.get("landmarks", []), "buttons": facts.get("buttons", 0)},
                    "summary": f"{facts.get('title', 'Untitled')}: {len(facts.get('links', []))} links, {len(facts.get('forms', []))} forms, {facts.get('text_length', 0)} characters of text.",
                    "screenshot": shot_path,
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                }
            finally:
                try:
                    await browser.close()
                except Exception:  # noqa: BLE001
                    pass

    def compare_screenshots(self, first: str, second: str, *, output: str = "") -> dict:
        try:
            from PIL import Image, ImageChops
        except Exception:  # noqa: BLE001
            raise NotConfigured("Screenshot comparison needs Pillow: pip install pillow")
        a_path, b_path = Path(first), Path(second)
        if not a_path.is_file() or not b_path.is_file():
            raise ValueError("Both screenshot files must exist")
        a, b = Image.open(a_path).convert("RGB"), Image.open(b_path).convert("RGB")
        if a.size != b.size:
            b = b.resize(a.size)
        diff = ImageChops.difference(a, b)
        bbox = diff.getbbox()
        pixels = a.size[0] * a.size[1]
        non_zero = sum(1 for px in diff.getdata() if px != (0, 0, 0))
        out = ""
        if output:
            out = str(Path(output))
            diff.save(out)
        return {
            "changed_pixels": non_zero,
            "total_pixels": pixels,
            "changed_ratio": round(non_zero / pixels, 4) if pixels else 0.0,
            "bounding_box": list(bbox) if bbox else None,
            "diff_image": out,
        }
