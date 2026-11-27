"""Upstream client: proxy rotation, cross-proxy retries, streaming."""
import asyncio
import random

import httpx

from app.pool import ProxyPool


class UpstreamUnavailable(Exception):
    pass


class UpstreamHTTPError(Exception):
    def __init__(self, status: int, body: str):
        self.status = status
        self.body = body
        super().__init__(f"upstream {status}: {body[:120]}")


class Upstream:
    def __init__(self, base: str, pool: ProxyPool, transport=None):
        self.base = base.rstrip("/")
        self.pool = pool
        self._transport = transport

    async def _sleep(self, seconds: float):
        """Retry delay; instance-level so tests can stub it out."""
        await asyncio.sleep(seconds)

    def _client(self, entry) -> httpx.AsyncClient:
        kwargs = dict(
            timeout=httpx.Timeout(130.0, connect=15.0),
            headers={"User-Agent": "RotatingLLMGateway/1.0"},
        )
        if self._transport is not None:
            kwargs["transport"] = self._transport  # test mode: mock wins over proxy
        elif entry.url:
            kwargs["proxy"] = entry.url
        return httpx.AsyncClient(**kwargs)

    async def request(self, method: str, path: str, *, json_body=None, params=None,
                      attempts: int = 4):
        """Non-stream request with cross-proxy retries. Returns (entry, client, resp)."""
        last = "no proxies available"
        for attempt in range(attempts):
            entry = await self.pool.acquire()
            client = self._client(entry)
            req = client.build_request(method, self.base + path,
                                       json=json_body, params=params)
            try:
                resp = await client.send(req)
            except httpx.HTTPError as exc:
                await client.aclose()
                self.pool.note_error(entry)
                self.pool.release(entry)
                last = "network error: %s" % exc
                await self._sleep(1.0 + attempt + random.random())
                continue
            self.pool.release(entry)
            self.pool.note_result(entry, resp.status_code, resp.text[:400])
            if resp.status_code in (429, 503) and attempt < attempts - 1:
                await self._sleep(2.0 + attempt * 1.5 + random.random())
                continue
            return entry, client, resp
        raise UpstreamUnavailable(last)

    async def open_stream(self, payload: dict, attempts: int = 4):
        """Acquire a proxy and open a streaming POST /chat/completions.
        Caller MUST close resp+client and release the entry."""
        last = "no proxies available"
        for attempt in range(attempts):
            entry = await self.pool.acquire()
            client = self._client(entry)
            req = client.build_request("POST", self.base + "/v1/chat/completions",
                                       json=payload)
            try:
                resp = await client.send(req, stream=True)
            except httpx.HTTPError as exc:
                await client.aclose()
                self.pool.note_error(entry)
                self.pool.release(entry)
                last = "network error: %s" % exc
                await self._sleep(1.0 + attempt + random.random())
                continue
            if resp.status_code != 200:
                body = (await resp.aread()).decode("utf-8", "replace")[:400]
                await resp.aclose()
                await client.aclose()
                self.pool.release(entry)
                self.pool.note_result(entry, resp.status_code, body)
                if resp.status_code in (429, 503) and attempt < attempts - 1:
                    await self._sleep(2.0 + attempt * 1.5 + random.random())
                    continue
                raise UpstreamHTTPError(resp.status_code, body)
            return entry, client, resp
        raise UpstreamUnavailable(last)
