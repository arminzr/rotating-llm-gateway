"""Rotating LLM Gateway - OpenAI-compatible API over a rotating proxy pool.

Upstream: keyless APIsFreeLLM. Per-IP upstream limits are multiplied by the
number of healthy egress IPs in the pool.
"""
import asyncio
import json
import os
import time

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel

from app.pool import ProxyPool
from app.upstream import Upstream, UpstreamHTTPError, UpstreamUnavailable

BASE = os.getenv("UPSTREAM_BASE", "https://api.apisfreellm.com").rstrip("/")
POOL_PATH = os.getenv("POOL_PATH", "config/proxies.json")
API_KEY = os.getenv("GATEWAY_API_KEY", "")
ENABLE_HEALTHCHECK = os.getenv("ENABLE_HEALTHCHECK", "1") != "0"
ENABLE_AUTOPOOL = os.getenv("ENABLE_AUTOPOOL", "1") != "0"
MAX_BODY = 1_000_000

pool = ProxyPool(POOL_PATH)
upstream = Upstream(BASE, pool)
app = FastAPI(title="Rotating LLM Gateway", version="1.0.0")


def _check_key(request: Request):
    if not API_KEY:
        return
    authz = request.headers.get("authorization", "")
    token = authz[7:].strip() if authz.lower().startswith("bearer ") else ""
    token = token or request.headers.get("x-api-key", "")
    if token != API_KEY:
        raise HTTPException(status_code=401, detail="invalid api key")


def _clamp(payload: dict) -> dict:
    if not isinstance(payload.get("messages"), list) or not payload["messages"]:
        raise HTTPException(400, "messages must be a non-empty array")
    payload["model"] = "free-ai"
    try:
        mt = int(payload.get("max_tokens") or 8192)
    except (TypeError, ValueError):
        mt = 8192
    payload["max_tokens"] = max(1, min(mt, 16000))
    return payload


async def _autodetect():
    if not ENABLE_AUTOPOOL:
        return
    pool.add(None)  # direct egress
    for port in (1089, 1080):
        try:
            _, w = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port), timeout=1.0)
            w.close()
            pool.add("socks5://127.0.0.1:%d" % port)
        except (OSError, asyncio.TimeoutError):
            pass
    for u in filter(None, (x.strip() for x in os.getenv("EXTRA_PROXIES", "").split(","))):
        pool.add(u)


async def _health_loop():
    while True:
        await asyncio.sleep(60)
        for e in list(pool.entries.values()):
            if e.enabled and e.consecutive_failures == 0:
                continue
            try:
                client, resp = await _one(e, "GET", "/health")
                ok = resp.status_code == 200
                await client.aclose()
            except httpx.HTTPError:
                ok = False
            if ok:
                e.enabled = True
                e.consecutive_failures = 0
                e.cooldown_until = 0.0
                pool.save()


async def _one(entry, method, path, **kw):
    client = upstream._client(entry)
    req = client.build_request(method, upstream.base + path, **kw)
    resp = await client.send(req)
    return client, resp


@app.on_event("startup")
async def startup():
    await _autodetect()
    if ENABLE_HEALTHCHECK:
        app.state.health_task = asyncio.create_task(_health_loop())


@app.get("/health")
async def health():
    return {"status": "ok", "brand": "Rotating LLM Gateway", "upstream": BASE,
            "pool_size": len(pool.entries),
            "pool_enabled": sum(1 for e in pool.entries.values() if e.enabled)}


@app.get("/v1/models", dependencies=[Depends(_check_key)])
async def models():
    return {"object": "list", "data": [
        {"id": "free-ai", "object": "model", "owned_by": "apisfreellm"}]}


@app.post("/v1/chat/completions", dependencies=[Depends(_check_key)])
async def chat_completions(request: Request):
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "request body too large (upstream cap: 1MB)")
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(400, "invalid json")
    payload = _clamp(payload)

    if payload.get("stream"):
        try:
            entry, client, resp = await upstream.open_stream(payload)
        except UpstreamUnavailable as exc:
            return JSONResponse({"error": {"message": str(exc),
                                           "type": "gateway_unavailable", "code": 503}},
                                status_code=503)
        except UpstreamHTTPError as exc:
            status = 503 if exc.status in (429, 503) else exc.status
            return JSONResponse({"error": {"message": exc.body[:400],
                                           "type": "upstream_error", "code": status}},
                                status_code=status)

        async def gen():
            try:
                async for line in resp.aiter_lines():
                    if line:
                        yield line + "\n"
            finally:
                await resp.aclose()
                await client.aclose()
                pool.release(entry)
        return StreamingResponse(gen(), media_type="text/event-stream")

    try:
        entry, client, resp = await upstream.request(
            "POST", "/v1/chat/completions", json_body=payload)
    except UpstreamUnavailable as exc:
        return JSONResponse({"error": {"message": str(exc),
                                       "type": "gateway_unavailable", "code": 503}},
                            status_code=503)
    try:
        try:
            data = resp.json()
        except ValueError:
            data = {"raw": resp.text[:400]}
        if resp.status_code == 200:
            return JSONResponse(data)
        code = 503 if resp.status_code in (429, 503) else resp.status_code
        err = data.get("error", {"message": resp.text[:400], "type": "upstream_error"})
        return JSONResponse({"error": {**err, "code": code,
                                       "upstream_status": resp.status_code}},
                            status_code=code)
    finally:
        await client.aclose()


@app.post("/v1/completions", dependencies=[Depends(_check_key)])
async def completions(request: Request):
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise HTTPException(413, "request body too large")
    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(400, "invalid json")
    if not payload.get("prompt"):
        raise HTTPException(400, "prompt required")
    payload["model"] = "free-ai"
    try:
        entry, client, resp = await upstream.request(
            "POST", "/v1/completions", json_body=payload)
    except UpstreamUnavailable as exc:
        return JSONResponse({"error": {"message": str(exc), "code": 503}}, status_code=503)
    try:
        return JSONResponse(resp.json(), status_code=resp.status_code)
    except ValueError:
        return JSONResponse({"error": {"message": resp.text[:400], "code": 502}},
                            status_code=502)
    finally:
        await client.aclose()


@app.get("/ask", dependencies=[Depends(_check_key)])
async def ask(q: str, system: str | None = None, max_tokens: int | None = None,
              format: str | None = None):
    params = {"q": q}
    if system:
        params["system"] = system
    if max_tokens:
        params["max_tokens"] = str(max_tokens)
    if format:
        params["format"] = format
    try:
        entry, client, resp = await upstream.request("GET", "/ask", params=params)
    except UpstreamUnavailable as exc:
        return PlainTextResponse(str(exc), status_code=503)
    text = resp.text
    await client.aclose()
    return PlainTextResponse(text, status_code=200 if resp.status_code == 200 else 502)


# ---- admin ---------------------------------------------------------------

class ProxyIn(BaseModel):
    url: str | None = None
    urls: list[str] | None = None


@app.get("/admin/proxies", dependencies=[Depends(_check_key)])
async def admin_list():
    return {"proxies": pool.stats()}


@app.post("/admin/proxies", dependencies=[Depends(_check_key)])
async def admin_add(body: ProxyIn):
    urls = body.urls if body.urls is not None else ([body.url] if body.url is not None else [])
    if not urls:
        raise HTTPException(400, "url or urls required")
    ids = []
    for u in urls:
        u = (u or "").strip() or None
        if u and not u.startswith(("http://", "https://", "socks5://", "socks5h://")):
            raise HTTPException(400, "unsupported proxy scheme: %s" % u)
        ids.append(pool.add(u))
    return {"added": ids}


@app.delete("/admin/proxies/{pid}", dependencies=[Depends(_check_key)])
async def admin_delete(pid: str):
    if not pool.remove(pid):
        raise HTTPException(400, "proxy busy or unknown")
    return {"removed": pid}


@app.post("/admin/proxies/{pid}/enable", dependencies=[Depends(_check_key)])
async def admin_enable(pid: str):
    if not pool.set_enabled(pid, True):
        raise HTTPException(404, "unknown proxy")
    return {"id": pid, "enabled": True}


@app.post("/admin/proxies/{pid}/disable", dependencies=[Depends(_check_key)])
async def admin_disable(pid: str):
    if not pool.set_enabled(pid, False):
        raise HTTPException(404, "unknown proxy")
    return {"id": pid, "enabled": False}


@app.post("/admin/proxies/{pid}/test", dependencies=[Depends(_check_key)])
async def admin_test(pid: str):
    e = pool.get(pid)
    if e is None:
        raise HTTPException(404, "unknown proxy")
    t0 = time.time()
    try:
        client, resp = await _one(e, "GET", "/health")
        dt = round(time.time() - t0, 2)
        body = resp.text[:200]
        status = resp.status_code
        await client.aclose()
        pool.note_result(e, status, body)
        return {"proxy": e.label, "status": status, "latency_s": dt, "body": body}
    except httpx.HTTPError as exc:
        pool.note_error(e)
        return {"proxy": e.label, "status": "error", "error": str(exc)}
