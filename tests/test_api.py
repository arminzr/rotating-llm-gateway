import asyncio

import httpx


def build_app(monkeypatch, tmp_path, handler, api_key="secret"):
    monkeypatch.setenv("GATEWAY_API_KEY", api_key)
    monkeypatch.setenv("ENABLE_HEALTHCHECK", "0")
    monkeypatch.setenv("ENABLE_AUTOPOOL", "0")
    monkeypatch.setenv("POOL_PATH", str(tmp_path / "proxies.json"))
    import app.main as m
    transport = httpx.MockTransport(handler)
    m.pool = m.ProxyPool(tmp_path / "proxies.json", spacing=0.0, transport=transport)
    m.upstream = m.Upstream(m.BASE, m.pool, transport=transport)
    m.pool.add("socks5://10.9.9.1:1080")
    m.pool.add("socks5://10.9.9.2:1080")
    m.API_KEY = api_key

    async def _no_sleep(_seconds):
        return None
    m.upstream._sleep = _no_sleep
    return m


def client_for(m):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=m.app),
                             base_url="http://test")


def handler_ok(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("/chat/completions"):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "pong"}}], "model": "free-ai"})
    if request.url.path.endswith("/models"):
        return httpx.Response(200, json={"data": []})
    return httpx.Response(200, json={"status": "ok"})


def test_chat_requires_key(monkeypatch, tmp_path):
    m = build_app(monkeypatch, tmp_path, handler_ok)

    async def main():
        async with client_for(m) as c:
            r1 = await c.post("/v1/chat/completions",
                              json={"messages": [{"role": "user", "content": "hi"}]})
            r2 = await c.post("/v1/chat/completions",
                              json={"messages": [{"role": "user", "content": "hi"}]},
                              headers={"Authorization": "Bearer secret"})
        return r1, r2

    r1, r2 = asyncio.run(main())
    assert r1.status_code == 401
    assert r2.status_code == 200
    assert r2.json()["choices"][0]["message"]["content"] == "pong"


def test_chat_stream_passthrough(monkeypatch, tmp_path):
    def handler_stream(request: httpx.Request) -> httpx.Response:
        body = 'data: {"choices":[{"delta":{"content":"he"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, content=body.encode(),
                              headers={"content-type": "text/event-stream"})

    m = build_app(monkeypatch, tmp_path, handler_stream)

    async def main():
        async with client_for(m) as c:
            chunks = []
            async with c.stream("POST", "/v1/chat/completions",
                                json={"messages": [{"role": "user", "content": "hi"}],
                                      "stream": True},
                                headers={"Authorization": "Bearer secret"}) as r:
                assert r.status_code == 200
                async for chunk in r.aiter_text():
                    chunks.append(chunk)
        return "".join(chunks)

    text = asyncio.run(main())
    assert "[DONE]" in text and "delta" in text


def test_429_switches_proxy(monkeypatch, tmp_path):
    calls = {"n": 0}

    def handler_429_then_ok(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 1:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    m = build_app(monkeypatch, tmp_path, handler_429_then_ok)

    async def main():
        async with client_for(m) as c:
            return await c.post("/v1/chat/completions",
                                json={"messages": [{"role": "user", "content": "hi"}]},
                                headers={"Authorization": "Bearer secret"})

    r = asyncio.run(main())
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "ok"
    assert calls["n"] >= 2
    hot = [e for e in m.pool.entries.values() if e.total_429 > 0]
    assert len(hot) >= 1


def test_admin_add_remove(monkeypatch, tmp_path):
    m = build_app(monkeypatch, tmp_path, handler_ok)

    async def main():
        async with client_for(m) as c:
            h = {"Authorization": "Bearer secret"}
            n0 = len((await c.get("/admin/proxies", headers=h)).json()["proxies"])
            r = await c.post("/admin/proxies", json={"url": "socks5://10.5.5.5:1080"},
                             headers=h)
            pid = r.json()["added"][0]
            rd = await c.delete("/admin/proxies/" + pid, headers=h)
            n1 = len((await c.get("/admin/proxies", headers=h)).json()["proxies"])
        return n0, r.status_code, rd.status_code, n1

    n0, rc_add, rc_del, n1 = asyncio.run(main())
    assert rc_add == 200 and rc_del == 200 and n1 == n0


def test_max_tokens_clamped(monkeypatch, tmp_path):
    seen = {}

    def handler_cap(request: httpx.Request) -> httpx.Response:
        seen.update(request.read() and __import__("json").loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]})

    m = build_app(monkeypatch, tmp_path, handler_cap)

    async def main():
        async with client_for(m) as c:
            return await c.post("/v1/chat/completions",
                                json={"messages": [{"role": "user", "content": "hi"}],
                                      "max_tokens": 99999},
                                headers={"Authorization": "Bearer secret"})

    r = asyncio.run(main())
    assert r.status_code == 200
    assert seen["max_tokens"] == 16000
    assert seen["model"] == "free-ai"
