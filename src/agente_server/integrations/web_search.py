from __future__ import annotations

import html
import json
import os
import re
import subprocess
import ssl
import urllib.parse
import urllib.request
from urllib.parse import urlparse
from dataclasses import dataclass

try:
    import certifi
except Exception:  # pragma: no cover
    certifi = None


@dataclass
class WebResult:
    title: str
    url: str
    snippet: str


class WebSearchIntegration:
    def __init__(self, timeout_seconds: int = 8) -> None:
        self.timeout_seconds = timeout_seconds
        self.searxng_url = os.getenv("SEARXNG_URL", "http://127.0.0.1:18888").rstrip("/")
        self._ssl_contexts: list[ssl.SSLContext] = []
        if certifi is not None:
            try:
                self._ssl_contexts.append(ssl.create_default_context(cafile=certifi.where()))
            except Exception:
                pass
        try:
            self._ssl_contexts.append(ssl.create_default_context())
        except Exception:
            pass
        # Last-resort fallback for environments with TLS interception.
        self._ssl_contexts.append(ssl._create_unverified_context())

    def _urlopen(self, req: urllib.request.Request):
        last_exc: Exception | None = None
        for ctx in self._ssl_contexts:
            try:
                return urllib.request.urlopen(req, timeout=self.timeout_seconds, context=ctx)
            except Exception as exc:
                last_exc = exc
                continue
        if last_exc is not None:
            raise last_exc
        return urllib.request.urlopen(req, timeout=self.timeout_seconds)

    def search(self, query: str, max_results: int = 5) -> tuple[bool, list[WebResult] | str]:
        q = query.strip()
        if not q:
            return False, "Empty query"

        ok, searx_results = self._search_via_searxng(q, max_results=max_results)
        if ok and searx_results:
            return True, searx_results

        ok, json_results = self._search_via_json_api(q, max_results=max_results)
        if ok and json_results:
            return True, json_results

        url = "https://duckduckgo.com/html/?q=" + urllib.parse.quote_plus(q)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 Assistant/1.0"})
        try:
            with self._urlopen(req) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
        except Exception as exc:
            return False, f"Web search error: {exc}"

        results: list[WebResult] = []
        pattern = re.compile(
            r'<a[^>]+class="result__a"[^>]+href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>.*?'
            r'<a[^>]+class="result__snippet"[^>]*>(?P<snippet>.*?)</a>',
            flags=re.IGNORECASE | re.DOTALL,
        )
        for m in pattern.finditer(body):
            href = html.unescape(m.group("href"))
            title = re.sub(r"<.*?>", "", m.group("title"))
            snippet = re.sub(r"<.*?>", "", m.group("snippet"))
            href = self._extract_real_url(href)
            if not href:
                continue
            results.append(
                WebResult(
                    title=html.unescape(title).strip(),
                    url=href.strip(),
                    snippet=html.unescape(snippet).strip(),
                )
            )
            if len(results) >= max_results:
                break

        # Fallback parser for older/newer DDG templates.
        if not results:
            fallback = re.compile(r'<a[^>]+href="(?P<href>/l/\?kh=[^"]+|https?://[^"]+)"[^>]*>(?P<title>.*?)</a>', re.IGNORECASE)
            for m in fallback.finditer(body):
                href = self._extract_real_url(html.unescape(m.group("href")))
                title = re.sub(r"<.*?>", "", m.group("title")).strip()
                if not href or not title:
                    continue
                results.append(WebResult(title=html.unescape(title), url=href, snippet=""))
                if len(results) >= max_results:
                    break

        if not results:
            return False, "No web results found"
        return True, results

    def _search_via_searxng(self, query: str, max_results: int = 5) -> tuple[bool, list[WebResult]]:
        if not self.searxng_url:
            return False, []

        url = self.searxng_url + "/search?" + urllib.parse.urlencode({
            "q": query,
            "format": "json",
            "language": "it-IT",
        })
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 Assistant/1.0"})
        try:
            with self._urlopen(req) as resp:
                data = resp.read().decode("utf-8", errors="ignore")
        except Exception:
            return False, []

        try:
            payload = json.loads(data)
        except Exception:
            return False, []

        results: list[WebResult] = []
        for item in payload.get("results", [])[:max_results * 2]:
            title = str(item.get("title") or "").strip()
            link = str(item.get("url") or item.get("link") or "").strip()
            snippet = str(item.get("content") or item.get("snippet") or "").strip()
            if not title or not link:
                continue
            results.append(WebResult(title=title, url=link, snippet=snippet))
            if len(results) >= max_results:
                break
        return True, results

    def _search_via_json_api(self, query: str, max_results: int = 5) -> tuple[bool, list[WebResult]]:
        url = (
            "https://api.duckduckgo.com/?"
            + urllib.parse.urlencode(
                {
                    "q": query,
                    "format": "json",
                    "no_html": "1",
                    "skip_disambig": "1",
                }
            )
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 Assistant/1.0"})
        try:
            with self._urlopen(req) as resp:
                data = resp.read().decode("utf-8", errors="ignore")
        except Exception:
            return False, []

        try:
            import json

            payload = json.loads(data)
        except Exception:
            return False, []

        results: list[WebResult] = []
        for item in payload.get("RelatedTopics", []):
            if "FirstURL" in item and "Text" in item:
                results.append(
                    WebResult(
                        title=str(item["Text"]).split(" - ")[0].strip(),
                        url=str(item["FirstURL"]).strip(),
                        snippet=str(item["Text"]).strip(),
                    )
                )
            for sub in item.get("Topics", []) if isinstance(item, dict) else []:
                if "FirstURL" in sub and "Text" in sub:
                    results.append(
                        WebResult(
                            title=str(sub["Text"]).split(" - ")[0].strip(),
                            url=str(sub["FirstURL"]).strip(),
                            snippet=str(sub["Text"]).strip(),
                        )
                    )
            if len(results) >= max_results:
                break

        if payload.get("AbstractURL") and payload.get("AbstractText"):
            results.insert(
                0,
                WebResult(
                    title=str(payload.get("Heading") or query),
                    url=str(payload["AbstractURL"]).strip(),
                    snippet=str(payload["AbstractText"]).strip(),
                ),
            )

        dedup: dict[str, WebResult] = {}
        for r in results:
            if r.url and r.url not in dedup:
                dedup[r.url] = r
        out = list(dedup.values())[:max_results]
        return True, out

    @staticmethod
    def _extract_real_url(raw: str) -> str:
        if raw.startswith("//duckduckgo.com/l/?"):
            raw = raw.replace("//duckduckgo.com/l/?", "/l/?", 1)
        if raw.startswith("https://duckduckgo.com/l/?"):
            raw = raw.replace("https://duckduckgo.com/l/?", "/l/?", 1)
        if raw.startswith("http://duckduckgo.com/l/?"):
            raw = raw.replace("http://duckduckgo.com/l/?", "/l/?", 1)
        if raw.startswith("/l/?"):
            parsed = urllib.parse.urlparse(raw)
            q = urllib.parse.parse_qs(parsed.query)
            target = q.get("uddg", [""])[0]
            return urllib.parse.unquote(target)
        return raw

    @staticmethod
    def maybe_open_in_safari(url: str, open_requested: bool) -> None:
        if not open_requested:
            return
        subprocess.run(["open", "-a", "Safari", url], check=False)

    def fetch_page_excerpt(self, url: str, max_chars: int = 1800) -> tuple[bool, str]:
        normalized_url = self._extract_real_url(url)
        if normalized_url.startswith("//"):
            normalized_url = "https:" + normalized_url
        if not (normalized_url.startswith("http://") or normalized_url.startswith("https://")):
            return False, f"invalid_url: {normalized_url}"

        req = urllib.request.Request(normalized_url, headers={"User-Agent": "Mozilla/5.0 Assistant/1.0"})
        try:
            with self._urlopen(req) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
        except Exception as exc:
            return False, f"fetch_error: {exc}"

        # Remove non-content blocks then collapse to plain text.
        body = re.sub(r"(?is)<script.*?>.*?</script>", " ", body)
        body = re.sub(r"(?is)<style.*?>.*?</style>", " ", body)
        body = re.sub(r"(?is)<noscript.*?>.*?</noscript>", " ", body)
        text = re.sub(r"(?is)<[^>]+>", " ", body)
        text = html.unescape(text)
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            return False, "empty_page_text"
        return True, text[:max_chars]

    @staticmethod
    def domain_of(url: str) -> str:
        try:
            return (urlparse(url).netloc or "").lower()
        except Exception:
            return ""
