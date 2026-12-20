from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from urllib.parse import urlsplit
import uuid

import aiohttp
from aiohttp import web


class Identity:
    def __init__(self, endpoint: str, client: aiohttp.ClientSession):
        url = urlsplit(endpoint)
        if url.scheme != "https" or url.query or url.fragment or url.username:
            raise ValueError("identity_url_requires_https")
        self.endpoint, self.client = endpoint, client
        self.cache: dict[str, tuple[float, str]] = {}

    async def account(self, session: str, *, fresh: bool = False) -> str:
        if not re.fullmatch(r"FGS_[A-Za-z0-9_-]{43}", session):
            raise web.HTTPUnauthorized(text='{"error":"unauthorized"}', content_type="application/json")
        key = hashlib.sha256(session.encode()).hexdigest()
        cached = self.cache.get(key)
        if not fresh and cached and time.monotonic() - cached[0] < 3:
            return cached[1]
        for attempt in range(2):
            try:
                account = await self._lookup(session)
                break
            except web.HTTPUnauthorized:
                self.cache.pop(key, None)
                raise
            except (aiohttp.ClientError, TimeoutError, OSError, json.JSONDecodeError):
                if not attempt:
                    await asyncio.sleep(0.15)
                    continue
                raise web.HTTPServiceUnavailable() from None
            except (TypeError, ValueError, AttributeError, KeyError):
                raise web.HTTPServiceUnavailable() from None
        if len(self.cache) >= 1024:
            self.cache = {k: v for k, v in self.cache.items() if time.monotonic() - v[0] < 3}
        self.cache[key] = (time.monotonic(), account)
        return account

    async def _lookup(self, session):
        async with asyncio.timeout(4):
            async with self.client.post(self.endpoint, json={"action": "session", "session": session},
                                        allow_redirects=False, timeout=aiohttp.ClientTimeout(total=10)) as response:
                if response.status in (401, 403):
                    raise web.HTTPUnauthorized(text='{"error":"unauthorized"}', content_type="application/json")
                if 500 <= response.status < 600:
                    raise ConnectionError("identity_unavailable")
                if response.status != 200:
                    raise ValueError("identity_unavailable")
                raw = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    if len(raw) + len(chunk) > 8192:
                        raise ValueError("identity_unavailable")
                    raw.extend(chunk)
                data = json.loads(raw)
                account = str(uuid.UUID(data["account_id"]))
                if data.get("error"):
                    raise ValueError("identity_unavailable")
                return account


def bearer(request: web.Request) -> str:
    value = request.headers.get("Authorization", "")
    return value[7:] if value.startswith("Bearer ") else ""
