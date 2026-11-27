import asyncio
import json
import time

from app.pool import ProxyPool, DAILY_MARKERS


def make_pool(tmp_path, spacing=0.0):
    return ProxyPool(tmp_path / "proxies.json", spacing=spacing)


def test_add_dedupe_and_persist(tmp_path):
    p = make_pool(tmp_path)
    a = p.add("socks5://1.1.1.1:1080")
    b = p.add("socks5://1.1.1.1:1080")
    assert a == b
    p2 = ProxyPool(tmp_path / "proxies.json", spacing=0.0)
    assert "socks5://1.1.1.1:1080" in [e.url for e in p2.entries.values()]


def test_rotation_across_proxies(tmp_path):
    p = make_pool(tmp_path)
    for i in range(3):
        p.add("socks5://10.0.0.%d:1080" % i)
    got = []
    for _ in range(3):
        e = asyncio.run(p.acquire())
        got.append(e.id)
        p.release(e)
    assert len(set(got)) == 3


def test_spacing_enforced(tmp_path):
    p = make_pool(tmp_path, spacing=0.05)
    pid = p.add("socks5://10.0.0.7:1080")
    e1 = asyncio.run(p.acquire())
    p.release(e1)
    t0 = time.time()
    e2 = asyncio.run(p.acquire())
    assert time.time() - t0 >= 0.04
    p.release(e2)


def test_daily_429_cooldown_until_midnight(tmp_path):
    p = make_pool(tmp_path)
    pid = p.add("socks5://10.0.0.9:1080")
    e = p.get(pid)
    p.note_result(e, 429, "Daily allowance used up, try after 00:00 UTC")
    assert e.cooldown_until > time.time() + 3600


def test_short_429_short_cooldown(tmp_path):
    p = make_pool(tmp_path)
    pid = p.add("socks5://10.0.0.9:1080")
    e = p.get(pid)
    p.note_result(e, 429, "slow down")
    assert 4 < e.cooldown_until - time.time() <= 6


def test_repeated_errors_disable(tmp_path):
    p = make_pool(tmp_path)
    pid = p.add("socks5://10.0.0.8:1080")
    e = p.get(pid)
    for _ in range(3):
        p.note_error(e)
    assert e.enabled is False
    assert p.set_enabled(pid, True) is True
    assert e.enabled is True
