"""Contexto de un sitio público para Opus, leído con Firecrawl (solo páginas públicas, sin formularios ni login)."""
import json
import os
import urllib.request
from urllib.parse import urlparse

API = "https://api.firecrawl.dev/v2"
MAX_CHARS = 6000


def _post(path, body, api_key, timeout=120):
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def site_from_url(url, site_id, max_pages=15, post=_post):
    api_key = os.environ.get("FIRECRAWL_API_KEY")
    if not api_key:
        raise RuntimeError("Falta FIRECRAWL_API_KEY para leer el sitio con Firecrawl.")
    host = urlparse(url).netloc
    links = post("/map", {"url": url, "limit": max_pages * 3, "includeSubdomains": False}, api_key).get("links", [])
    urls = [url] + [l["url"] if isinstance(l, dict) else l for l in links]
    seen, pages = set(), []
    for u in urls:
        if len(pages) >= max_pages:
            break
        if urlparse(u).netloc != host or u in seen:
            continue
        seen.add(u)
        data = post("/scrape", {"url": u, "formats": ["markdown"], "onlyMainContent": True}, api_key).get("data", {})
        text = (data.get("markdown") or "").strip()
        if text:
            pages.append({"path": urlparse(u).path or "/", "url": u, "text": text[:MAX_CHARS]})
    return {"site_id": site_id, "origin": f"páginas públicas de {host} leídas con Firecrawl", "pages": pages}
