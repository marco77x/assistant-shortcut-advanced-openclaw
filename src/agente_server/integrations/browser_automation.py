from __future__ import annotations

import asyncio
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class BrowserResult:
    ok: bool
    message: str
    action: str


class BrowserAutomationIntegration:
    """
    Lightweight browser automation wrapper (Playwright).
    Commands are intentionally explicit to keep behavior predictable.
    """

    def __init__(self) -> None:
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._last_error: str | None = None
        self._lock = asyncio.Lock()

    async def run(self, text: str, allow_side_effects: bool) -> tuple[str, str] | None:
        t = " ".join((text or "").split()).strip()
        if not t:
            return None
        normalized = self._normalize_natural_text(t)
        lower = normalized.lower()

        if not (
            lower.startswith("browser ")
            or " nel browser " in lower
            or lower.startswith("open nel browser ")
            or lower.startswith("vai su ")
            or self._looks_natural_browser_command(t.lower())
        ):
            return None

        if not await self._ensure_ready():
            detail = f"\nDettaglio: {self._last_error}" if self._last_error else ""
            return (
                "Browser automation is unavailable. Install Playwright with:\n"
                "1) pip install playwright\n"
                "2) playwright install chromium"
                + detail,
                "browser_missing_runtime",
            )

        # Read-only actions do not require side effects.
        read_only = (
            lower.startswith("browser read ")
            or lower.startswith("browser extract ")
            or lower.startswith("browser screenshot")
            or lower.startswith("browser status")
        )
        if not allow_side_effects and not read_only:
            return ("Browser operation blocked: enable ALLOW_APPLE_SIDE_EFFECTS=true.", "browser_blocked")

        async with self._lock:
            res = await self._dispatch(normalized)
        return (res.message, res.action)

    @staticmethod
    def _normalize_natural_text(text: str) -> str:
        """
        Accept natural shorthand:
        - "www.amazon.it e poi read titolo" -> "browser open www.amazon.it e poi browser read titolo"
        - "amazon.it read titolo" -> same behavior
        """
        t = " ".join((text or "").split()).strip()
        lower = t.lower()
        if lower.startswith("browser ") or lower.startswith("open nel browser "):
            return t
        if lower.startswith("close browser"):
            return "browser close"
        if lower.startswith("browser status"):
            return "browser status"
        if lower == "read titolo" or lower.startswith("read titolo "):
            return "browser read titolo"
        if lower == "read pagina" or lower.startswith("read pagina "):
            return "browser read"
        if lower.startswith("fai screenshot") or lower.startswith("screenshot browser"):
            return "browser screenshot"
        if "click il primo risultato" in lower:
            return "browser click_primo_risultato"
        if lower.startswith("search su google "):
            query = t[len("search su google ") :].strip()
            return f"browser search {query}"
        if lower.startswith("search nel browser "):
            query = t[len("search nel browser ") :].strip()
            return f"browser search {query}"
        m = re.search(r"(https?://[^\s]+|www\.[^\s]+|(?<!@)\b[a-z0-9-]+\.(?:it|com|net|org|io|ai|dev)\b)", lower)
        if not m:
            return t
        url = m.group(1)
        if "read titolo" in lower:
            return f"browser open {url} e poi browser read titolo"
        if lower.startswith("vai su ") or lower.startswith("open "):
            return f"browser open {url}"
        return f"browser open {url}"

    @staticmethod
    def _looks_natural_browser_command(lowered: str) -> bool:
        return any(
            k in lowered
            for k in [
                "search su google ",
                "search nel browser ",
                "click il primo risultato",
                "close browser",
                "browser status",
                "fai screenshot",
                "screenshot browser",
                "vai su ",
                "read titolo",
                "read pagina",
            ]
        )

    async def _ensure_ready(self) -> bool:
        if self._page is not None:
            return True
        try:
            from playwright.async_api import async_playwright
        except Exception:
            self._last_error = "import playwright.async_api failed"
            return False

        try:
            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=True)
            self._context = await self._browser.new_context()
            self._page = await self._context.new_page()
            self._last_error = None
            return True
        except Exception as exc:
            self._last_error = str(exc)
            await self._cleanup()
            return False

    async def _dispatch(self, text: str) -> BrowserResult:
        if " e poi " in text.lower():
            chunks = re.split(r"\s+e\s+poi\s+", text, flags=re.IGNORECASE)
            parts_out: list[str] = []
            last_action = "browser_sequence"
            last_ok = True
            for chunk in chunks:
                chunk = chunk.strip()
                if not chunk:
                    continue
                res = await self._dispatch_single(chunk)
                parts_out.append(res.message)
                last_action = res.action
                last_ok = last_ok and res.ok
                if not res.ok:
                    break
            return BrowserResult(last_ok, "\n".join(parts_out), last_action)
        return await self._dispatch_single(text)

    async def _dispatch_single(self, text: str) -> BrowserResult:
        parts = shlex.split(text)
        if len(parts) < 2:
            return BrowserResult(False, "Invalid browser command.", "browser_error")

        # Normalize aliases.
        if parts[0].lower() == "open" and len(parts) >= 4 and parts[1].lower() == "nel" and parts[2].lower() == "browser":
            parts = ["browser", "open"] + parts[3:]
        elif parts[0].lower() == "vai" and len(parts) >= 3 and parts[1].lower() == "su":
            parts = ["browser", "open"] + parts[2:]
        elif parts[0].lower() in {"open", "search", "click", "type", "read", "extract", "screenshot", "status", "close"}:
            parts = ["browser"] + parts

        if parts[0].lower() != "browser":
            return BrowserResult(False, "Usa il prefisso `browser`.", "browser_error")

        cmd = parts[1].lower() if len(parts) > 1 else ""
        args = parts[2:]

        try:
            if cmd in {"open", "open"}:
                return await self._cmd_open(args)
            if cmd == "search":
                return await self._cmd_search(args)
            if cmd == "click":
                return await self._cmd_click(args)
            if cmd == "click_primo_risultato":
                return await self._cmd_click_first_result()
            if cmd == "type":
                return await self._cmd_type(args)
            if cmd in {"read", "extract"}:
                return await self._cmd_read(args)
            if cmd == "screenshot":
                return await self._cmd_screenshot(args)
            if cmd == "status":
                return await self._cmd_status()
            if cmd in {"close", "close"}:
                return await self._cmd_close()
            return BrowserResult(False, f"Unsupported browser command: {cmd}", "browser_error")
        except Exception as exc:
            return BrowserResult(False, f"Browser error: {exc}", "browser_error")

    async def _cmd_open(self, args: list[str]) -> BrowserResult:
        if not args:
            return BrowserResult(False, "Specify a URL.", "browser_open_error")
        url = args[0]
        if not (url.startswith("http://") or url.startswith("https://")):
            url = "https://" + url
        await self._page.goto(url, wait_until="domcontentloaded", timeout=20000)
        return BrowserResult(True, f"Opened in browser: {url}", "browser_open")

    async def _cmd_search(self, args: list[str]) -> BrowserResult:
        if not args:
            return BrowserResult(False, "Specify what to search for.", "browser_search_error")
        query = " ".join(args).strip()
        from urllib.parse import quote_plus

        url = "https://duckduckgo.com/?q=" + quote_plus(query)
        await self._page.goto(url, wait_until="domcontentloaded", timeout=20000)
        return BrowserResult(True, f"Browser search opened for: {query}", "browser_search")

    async def _cmd_click(self, args: list[str]) -> BrowserResult:
        if not args:
            return BrowserResult(False, "Specify a selector or text.", "browser_click_error")
        selector = " ".join(args).strip()
        if not selector:
            return BrowserResult(False, "Empty selector.", "browser_click_error")
        await self._page.click(selector, timeout=8000)
        return BrowserResult(True, f"Click executed on: {selector}", "browser_click")

    async def _cmd_type(self, args: list[str]) -> BrowserResult:
        # Syntax: browser type "<text>" in "<selector>"
        if len(args) < 3:
            return BrowserResult(
                False,
                'Use: browser type "<text>" in "<selector>"',
                "browser_type_error",
            )
        joined = " ".join(args)
        marker = " in "
        if marker not in joined:
            return BrowserResult(False, 'Invalid format. Missing "in".', "browser_type_error")
        text, selector = joined.split(marker, 1)
        text = text.strip().strip('"').strip("'")
        selector = selector.strip().strip('"').strip("'")
        if not text or not selector:
            return BrowserResult(False, "Missing text or selector.", "browser_type_error")
        await self._page.fill(selector, text, timeout=8000)
        return BrowserResult(True, f"Text inserted in {selector}.", "browser_type")

    async def _cmd_click_first_result(self) -> BrowserResult:
        selectors = [
            "#search a:has(h3)",
            "a:has(h3)",
            "#search a",
            "main a",
            "[data-testid='result-title-a']",
            ".result__a",
        ]
        for sel in selectors:
            try:
                loc = self._page.locator(sel).first
                if await loc.count() > 0:
                    await loc.click(timeout=5000)
                    return BrowserResult(True, "Opened the first result.", "browser_click_first_result")
            except Exception:
                continue
        try:
            href = await self._page.evaluate(
                """
                () => {
                  const deny = [
                    "google.com/preferences",
                    "google.com/advanced_search",
                    "accounts.google.com",
                    "policies.google.com",
                    "support.google.com",
                    "duckduckgo.com/settings",
                    "duckduckgo.com/about"
                  ];
                  const links = Array.from(document.querySelectorAll('a[href]'));
                  for (const a of links) {
                    const h = (a.getAttribute('href') || '').trim();
                    if (!h) continue;
                    const lower = h.toLowerCase();
                    if (!(lower.startsWith('http://') || lower.startsWith('https://'))) continue;
                    if (deny.some(d => lower.includes(d))) continue;
                    window.location.href = h;
                    return h;
                  }
                  return null;
                }
                """
            )
            if href:
                return BrowserResult(True, f"Aperto il primo risultato: {href}", "browser_click_first_result")
        except Exception:
            pass
        return BrowserResult(False, "I cannot find a clickable first result on the current page.", "browser_click_first_result_error")

    async def _cmd_read(self, args: list[str]) -> BrowserResult:
        if not args:
            title = await self._page.title()
            url = self._page.url
            return BrowserResult(True, f"Current page: {title}\nURL: {url}", "browser_read_page")
        selector = " ".join(args).strip()
        if selector.lower() == "titolo":
            title = (await self._page.title()).strip()
            return BrowserResult(True, title or "(empty title)", "browser_read_title")
        text = await self._page.inner_text(selector, timeout=8000)
        return BrowserResult(True, text[:4000], "browser_read_selector")

    async def _cmd_screenshot(self, args: list[str]) -> BrowserResult:
        target = args[0] if args else str(Path.home() / "Desktop" / "browser_capture.png")
        path = Path(target).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        await self._page.screenshot(path=str(path), full_page=True)
        return BrowserResult(True, f"Screenshot saved to: {path}", "browser_screenshot")

    async def _cmd_status(self) -> BrowserResult:
        if self._page is None:
            return BrowserResult(False, "Browser session is not active.", "browser_status")
        return BrowserResult(True, f"Active session.\nURL: {self._page.url}", "browser_status")

    async def _cmd_close(self) -> BrowserResult:
        await self._cleanup()
        return BrowserResult(True, "Browser session closed.", "browser_close")

    async def _cleanup(self) -> None:
        try:
            if self._page is not None:
                await self._page.close()
        except Exception:
            pass
        try:
            if self._context is not None:
                await self._context.close()
        except Exception:
            pass
        try:
            if self._browser is not None:
                await self._browser.close()
        except Exception:
            pass
        try:
            if self._playwright is not None:
                await self._playwright.stop()
        except Exception:
            pass
        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None
