from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class NotionPage:
    title: str
    url: str
    last_edited_time: str


class NotionIntegration:
    def __init__(
        self,
        token: str = "",
        notion_version: str = "2022-06-28",
        default_database_id: str = "",
        timeout_seconds: float = 12.0,
    ) -> None:
        self.token = (token or "").strip()
        self.notion_version = (notion_version or "").strip() or "2022-06-28"
        self.default_database_id = (default_database_id or "").strip()
        self.timeout_seconds = max(2.0, float(timeout_seconds))

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Notion-Version": self.notion_version,
            "Content-Type": "application/json",
        }

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[dict[str, Any], str]:
        if not self.enabled:
            return {}, "Notion is not configured (NOTION_TOKEN)."
        url = f"https://api.notion.com/v1{path}"
        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                resp = client.request(method, url, headers=self._headers(), json=(payload or None))
            if resp.status_code >= 400:
                body = resp.text[:600].replace("\n", " ").strip()
                return {}, f"Notion HTTP error {resp.status_code}: {body}"
            data = resp.json()
            if isinstance(data, dict):
                return data, ""
            return {}, "Invalid Notion response."
        except Exception as exc:
            return {}, f"Notion connection failed: {exc}"

    @staticmethod
    def _extract_title(properties: dict[str, Any]) -> str:
        for value in properties.values():
            if not isinstance(value, dict):
                continue
            if value.get("type") != "title":
                continue
            arr = value.get("title") or []
            parts: list[str] = []
            for item in arr:
                if not isinstance(item, dict):
                    continue
                plain = str(item.get("plain_text", "")).strip()
                if plain:
                    parts.append(plain)
            out = "".join(parts).strip()
            if out:
                return out
        return "(untitled)"

    def _resolve_db_title_property(self, database_id: str) -> tuple[str, str]:
        data, err = self._request("GET", f"/databases/{database_id}")
        if err:
            return "", err
        props = data.get("properties", {})
        if not isinstance(props, dict):
            return "", "Notion database has no valid properties."
        for prop_name, meta in props.items():
            if isinstance(meta, dict) and meta.get("type") == "title":
                return str(prop_name), ""
        return "", "No title-type property found in the Notion database."

    def get_status(self) -> tuple[bool, str]:
        data, err = self._request("GET", "/users/me")
        if err:
            return False, err
        name = str(data.get("name", "")).strip() or "utente"
        token_owner = data.get("type", "unknown")
        return True, f"Notion online: yes\nOwner: {name}\nIntegration type: {token_owner}"

    def search_pages(self, query: str, limit: int = 10) -> tuple[bool, str]:
        q = (query or "").strip()
        if not q:
            return False, "Empty query: use 'search notion <text>'."
        payload = {
            "query": q,
            "filter": {"property": "object", "value": "page"},
            "page_size": max(1, min(50, int(limit))),
        }
        data, err = self._request("POST", "/search", payload)
        if err:
            return False, err
        rows = data.get("results", [])
        if not isinstance(rows, list) or not rows:
            return True, "No Notion pages found."
        pages: list[NotionPage] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            props = row.get("properties", {})
            title = self._extract_title(props if isinstance(props, dict) else {})
            pages.append(
                NotionPage(
                    title=title,
                    url=str(row.get("url", "")).strip(),
                    last_edited_time=str(row.get("last_edited_time", "")).strip(),
                )
            )
        if not pages:
            return True, "No Notion pages found."
        out = []
        for i, p in enumerate(pages[: max(1, min(50, int(limit)))], start=1):
            date_part = f" | {p.last_edited_time}" if p.last_edited_time else ""
            url_part = f" | {p.url}" if p.url else ""
            out.append(f"{i}. {p.title}{date_part}{url_part}")
        return True, "Risultati Notion:\n" + "\n".join(out)

    def list_recent(self, limit: int = 10) -> tuple[bool, str]:
        dbid = self.default_database_id
        if not dbid:
            return False, "NOTION_DEFAULT_DATABASE_ID is not set."
        payload = {
            "page_size": max(1, min(50, int(limit))),
            "sorts": [{"timestamp": "last_edited_time", "direction": "descending"}],
        }
        data, err = self._request("POST", f"/databases/{dbid}/query", payload)
        if err:
            return False, err
        rows = data.get("results", [])
        if not isinstance(rows, list) or not rows:
            return True, "No pages in Notion database."
        out = []
        for i, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                continue
            props = row.get("properties", {})
            title = self._extract_title(props if isinstance(props, dict) else {})
            edited = str(row.get("last_edited_time", "")).strip()
            url = str(row.get("url", "")).strip()
            edited_part = f" | {edited}" if edited else ""
            url_part = f" | {url}" if url else ""
            out.append(f"{i}. {title}{edited_part}{url_part}")
        if not out:
            return True, "No pages in Notion database."
        return True, "Pagine Notion recenti:\n" + "\n".join(out[: max(1, min(50, int(limit)))])

    def create_page(self, title: str, body: str = "") -> tuple[bool, str]:
        dbid = self.default_database_id
        if not dbid:
            return False, "NOTION_DEFAULT_DATABASE_ID is not set."
        page_title = (title or "").strip()
        if not page_title:
            return False, "Titolo pagina vuoto."
        title_prop, err = self._resolve_db_title_property(dbid)
        if err:
            return False, err

        children: list[dict[str, Any]] = []
        text = (body or "").strip()
        if text:
            for raw_line in text.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                children.append(
                    {
                        "object": "block",
                        "type": "paragraph",
                        "paragraph": {"rich_text": [{"type": "text", "text": {"content": line[:1800]}}]},
                    }
                )
        payload: dict[str, Any] = {
            "parent": {"database_id": dbid},
            "properties": {
                title_prop: {
                    "title": [
                        {
                            "type": "text",
                            "text": {"content": page_title[:300]},
                        }
                    ]
                }
            },
        }
        if children:
            payload["children"] = children[:80]

        data, req_err = self._request("POST", "/pages", payload)
        if req_err:
            return False, req_err
        url = str(data.get("url", "")).strip()
        link_part = f"\n{url}" if url else ""
        return True, f"Done, I creato la pagina Notion '{page_title}'.{link_part}"
