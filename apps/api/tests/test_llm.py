"""AI transport: a misplaced OpenRouter key is re-routed, and OpenRouter is a
real path for every feature (not only Anthropic)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import llm
from app.config import Settings


def test_openrouter_key_in_the_anthropic_slot_is_rerouted():
    s = Settings(anthropic_api_key="sk-or-v1-abc", openrouter_api_key="")
    assert s.anthropic_api_key == "" and s.openrouter_api_key == "sk-or-v1-abc"
    both = Settings(anthropic_api_key="sk-or-v1-abc", openrouter_api_key="sk-or-v1-real")
    assert both.anthropic_api_key == "" and both.openrouter_api_key == "sk-or-v1-real"
    real = Settings(anthropic_api_key="sk-ant-xyz")
    assert real.anthropic_api_key == "sk-ant-xyz"


def _settings(**kw):
    base = dict(anthropic_api_key="", anthropic_model="m", openrouter_api_key="", openrouter_model="o")
    return SimpleNamespace(**{**base, **kw})


def test_complete_uses_openrouter_when_that_is_the_only_key(monkeypatch):
    sent = {}

    def fake_post(url, headers, json, timeout):
        sent.update(url=url, auth=headers["Authorization"], body=json)
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"choices": [{"finish_reason": "stop", "message": {"content": "hello"}}]})

    import httpx

    monkeypatch.setattr(httpx, "post", fake_post)
    monkeypatch.setattr(llm, "get_settings", lambda: _settings(openrouter_api_key="sk-or-k"))
    assert llm.has_llm() and llm.provider_name() == "openrouter:o"
    assert llm.complete("sys", "hi", max_tokens=16000) == "hello"
    assert sent["url"].startswith("https://openrouter.ai/") and sent["auth"] == "Bearer sk-or-k"
    assert sent["body"]["max_tokens"] == llm.OPENROUTER_MAX_TOKENS
    assert sent["body"]["messages"][0] == {"role": "system", "content": "sys"}


def test_complete_reports_truncation_and_missing_keys(monkeypatch):
    import httpx

    monkeypatch.setattr(httpx, "post", lambda *a, **k: SimpleNamespace(
        raise_for_status=lambda: None, json=lambda: {"choices": [{"finish_reason": "length", "message": {"content": "par"}}]}))
    monkeypatch.setattr(llm, "get_settings", lambda: _settings(openrouter_api_key="k"))
    with pytest.raises(ValueError):
        llm.complete("s", "p")
    monkeypatch.setattr(llm, "get_settings", lambda: _settings())
    assert not llm.has_llm()
    with pytest.raises(llm.NoLLMConfigured):
        llm.complete("s", "p")


def test_rewrite_works_through_openrouter(monkeypatch):
    from app import rewrite

    monkeypatch.setattr(rewrite, "has_llm", lambda: True)
    monkeypatch.setattr(rewrite, "complete", lambda system, prompt, **kw: '["Open the Settings page."]')
    assert rewrite.rewrite_lines(["um so open settings"]) == ["Open the Settings page."]


def test_zoom_suggestions_never_dead_end(monkeypatch):
    from app import rewrite

    scenes = [
        {"target": "Save button", "action": "click", "narration": "now save"},
        {"target": "Welcome", "action": "custom", "narration": "welcome to the overview"},
        {"target": "", "action": "custom", "narration": "notice the total here"},
        {"target": "Silence — add narration", "action": "custom", "narration": ""},
    ]
    monkeypatch.setattr(rewrite, "has_llm", lambda: False)
    zooms, source = rewrite.suggest_zooms_with_source(scenes)
    assert source == "rules"
    assert [z["zoom"] for z in zooms] == [True, False, True, False]
    assert zooms[0]["scale"] == 1.8  # short target = small on screen

    def boom(*_a, **_kw):
        raise RuntimeError("401 API key is invalid")

    monkeypatch.setattr(rewrite, "has_llm", lambda: True)
    monkeypatch.setattr(rewrite, "complete", boom)
    assert rewrite.suggest_zooms_with_source(scenes)[1] == "rules"  # a failing key falls back too


def test_zoom_route_returns_suggestions_without_a_key():
    from tests.helpers import client

    pid = client.post("/projects", json={"name": "zoom"}).json()["id"]
    r = client.post(f"/projects/{pid}/suggest-zooms", json={"scenes": [{"target": "Save", "action": "click", "narration": ""}]})
    assert r.status_code == 200 and r.json()["source"] == "rules" and r.json()["zooms"][0]["zoom"] is True


def test_zooms_are_batched_and_a_slow_batch_falls_back(monkeypatch):
    """162 scenes in one call took >60s behind the proxy (504). Batches run in
    parallel; the one that misses the deadline gets rules for just its scenes."""
    import json as _json
    import time

    from app import rewrite

    scenes = [{"target": "Save", "action": "click", "narration": ""} for _ in range(100)]

    def fake(system, prompt, **kw):
        listed = _json.loads(prompt.split("Scenes:\n", 1)[1])
        if len(listed) == 20:  # the last batch (80..99) is too slow
            time.sleep(1.0)
        return _json.dumps([{"i": 0, "scale": 1.6}])  # only the first scene of each batch

    monkeypatch.setattr(rewrite, "has_llm", lambda: True)
    monkeypatch.setattr(rewrite, "provider_name", lambda: "openrouter")
    monkeypatch.setattr(rewrite, "complete", fake)
    monkeypatch.setattr(rewrite, "AI_DEADLINE_S", 0.3)
    t0 = time.monotonic()
    zooms, source = rewrite.suggest_zooms_with_source(scenes)
    assert time.monotonic() - t0 < 0.9  # never waits for the slow batch
    assert len(zooms) == 100 and source == "mixed"
    assert zooms[0] == {"zoom": True, "scale": 1.6} and zooms[1]["zoom"] is False
    assert zooms[40]["zoom"] is True and zooms[41]["zoom"] is False
    assert all(z["zoom"] for z in zooms[80:])  # rules: every click zooms


def test_script_and_rewrite_batches_keep_existing_text_on_failure(monkeypatch):
    from app import rewrite

    calls = []

    def fake(system, prompt, **kw):
        calls.append(prompt)
        if len(calls) == 2:
            raise RuntimeError("upstream 502")
        return "[]"

    lines = [f"line {i}" for i in range(45)]
    monkeypatch.setattr(rewrite, "has_llm", lambda: True)
    monkeypatch.setattr(rewrite, "_parse", lambda text, n: [f"new {k}" for k in range(n)])
    monkeypatch.setattr(rewrite, "complete", fake)
    out = rewrite.rewrite_lines(lines)
    assert len(out) == 45 and len(calls) == 2
    changed = [o.startswith("new") for o in out]
    assert changed.count(True) in (30, 15) and changed.count(False) in (15, 30)
    assert all(o == lines[i] for i, o in enumerate(out) if not o.startswith("new"))

    scenes = [{"target": "x", "narration": f"old {i}", "seconds": 3} for i in range(45)]
    calls.clear()
    got = rewrite.generate_script(scenes)
    assert len(got) == 45
    assert all(g == f"old {i}" for i, g in enumerate(got) if not g.startswith("new"))


def test_generate_script_shows_the_model_each_scene_frame(monkeypatch):
    """The editor's Generate sends each scene's frame: the model then sees the
    screen and the call goes through the vision transport, in small batches.
    A scene without a frame is described in text; text-only requests keep the
    old path."""
    from app import rewrite
    from app.storage import store

    key = "sessions/s1/frames/frame_0001.jpg"
    p = store.local_path(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image

    Image.new("RGB", (1600, 900), (20, 120, 120)).save(p)

    seen: list[list] = []

    def fake_vision2(system, parts, **kw):
        seen.append(parts)
        assert "frame" in system.lower()
        return '["a", "b", "c"]'

    monkeypatch.setattr(rewrite, "has_llm", lambda: True)
    monkeypatch.setattr(rewrite, "complete_vision", fake_vision2)
    monkeypatch.setattr(rewrite, "complete", lambda *a, **k: (_ for _ in ()).throw(AssertionError("text path used")))
    scenes = [
        {"target": "Screen 1", "action": "custom", "narration": "", "seconds": 4, "screenshot": key},
        {"target": "Screen 2", "action": "custom", "narration": "", "seconds": 4, "screenshot": "missing/frame.jpg"},
        {"target": "Screen 3", "action": "custom", "narration": "", "seconds": 4, "screenshot": None},
    ]
    assert rewrite.generate_script(scenes) == ["a", "b", "c"]
    parts = seen[0]
    images = [x for x in parts if isinstance(x, bytes)]
    assert len(images) == 1 and images[0][:2] == b"\xff\xd8"  # one real frame, as JPEG
    assert "Frame for scene 1:" in parts and "Frame for scene 2:" not in parts
    assert "screenshot" not in parts[0]  # storage keys are not shown to the model

    # text-only request: unchanged path, no vision call
    monkeypatch.setattr(rewrite, "complete", lambda *a, **k: '["x"]')
    assert rewrite.generate_script([{"target": "t", "narration": "", "seconds": 2}]) == ["x"]
    assert len(seen) == 1


def _resp(status, body=None, headers=None):
    def raise_for_status():
        if status >= 400:
            raise RuntimeError(f"HTTP {status}")

    return SimpleNamespace(status_code=status, headers=headers or {}, raise_for_status=raise_for_status,
                           json=lambda: body)


def test_openrouter_retries_a_429_then_succeeds(monkeypatch):
    """A burst of parallel rewrite batches drew 429s; one retry after the
    server's Retry-After answers instead of failing AI Enhance outright."""
    import httpx

    ok = {"choices": [{"finish_reason": "stop", "message": {"content": "hi"}}]}
    replies = [_resp(429, headers={"retry-after": "2"}), _resp(200, ok)]
    waits: list[float] = []
    monkeypatch.setattr(httpx, "post", lambda *a, **k: replies.pop(0))
    monkeypatch.setattr(llm.time, "sleep", waits.append)
    monkeypatch.setattr(llm, "get_settings", lambda: _settings(openrouter_api_key="k"))
    assert llm.complete("s", "p") == "hi"
    assert len(waits) == 1 and 1.6 <= waits[0] <= 2.4  # Retry-After, jittered


def test_openrouter_429_after_every_retry_is_rate_limited(monkeypatch):
    import httpx

    calls = []
    monkeypatch.setattr(httpx, "post", lambda *a, **k: calls.append(1) or _resp(429))
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm, "get_settings", lambda: _settings(openrouter_api_key="k"))
    with pytest.raises(llm.RateLimited):
        llm.complete("s", "p")
    assert len(calls) == llm.ATTEMPTS


def test_rewrite_reports_lines_a_failed_batch_left_unchanged(monkeypatch):
    from app import rewrite

    calls = []

    def fake(system, prompt, **kw):
        calls.append(prompt)
        if len(calls) == 1:
            raise llm.RateLimited("rate limited by the AI provider (429)")
        return "[]"

    lines = [f"line {i}" for i in range(45)]
    monkeypatch.setattr(rewrite, "has_llm", lambda: True)
    monkeypatch.setattr(rewrite, "_parse", lambda text, n: [f"new {k}" for k in range(n)])
    monkeypatch.setattr(rewrite, "complete", fake)
    report: dict = {}
    out = rewrite.rewrite_lines(lines, report=report)
    assert report["unchanged"] == sum(1 for o in out if not o.startswith("new")) and report["unchanged"] in (15, 30)

    # every batch rate-limited: the caller gets RateLimited, not a generic error
    monkeypatch.setattr(rewrite, "complete", lambda *a, **k: (_ for _ in ()).throw(
        llm.RateLimited("rate limited by the AI provider (429)")))
    with pytest.raises(llm.RateLimited):
        rewrite.rewrite_lines(lines)
