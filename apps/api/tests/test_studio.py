"""AI Video: the chat API, the storyboard rules and the .pptx reader. No network:
the model is a stub, so these also pin down how often it is called."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from helpers import anon, client, other_client

from app import studio
from app.db import SessionLocal
from app.llm import RateLimited
from app.models import StudioProject
from app.pptxread import BadPptx, read_pptx
from app.routers import studio as route

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 8000
PLAN = {"reply": "Here it is", "title": "Demo", "scenes": [
    {"type": "hook", "lines": ["One", "Two"], "narration": "One. Two."},
    {"type": "points", "title": "Why", "points": ["A", "B"], "narration": "Because."},
    {"type": "outro", "title": "Bye", "cta": "Start", "narration": "Bye."},
]}


@pytest.fixture
def ai(monkeypatch):
    """A stub model: queue answers in `.answers`, read prompts from `.prompts`."""
    class Stub:
        answers: list = [PLAN]
        prompts: list[str] = []
        models: list = []

    stub = Stub()
    stub.answers, stub.prompts, stub.models = [PLAN], [], []

    def fake(system, prompt, *, model=None, **_):
        stub.prompts.append(prompt)
        stub.models.append(model)
        a = stub.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, str) else json.dumps(a)

    monkeypatch.setattr(studio, "complete", fake)
    monkeypatch.setattr(route, "has_llm", lambda: True)
    monkeypatch.setattr(route, "enqueue_studio", lambda *_: None)
    return stub


def make() -> str:
    r = client.post("/studio", json={})
    assert r.status_code == 201, r.text
    return r.json()["project_id"]


def say(pid: str, text: str = "Make a video"):
    return client.post(f"/studio/{pid}/messages", json={"text": text, "minutes": 1})


def set_status(pid: str, **values) -> None:
    with SessionLocal() as db:
        row = db.query(StudioProject).filter_by(project_id=pid).one()
        for k, v in values.items():
            setattr(row, k, v)
        db.commit()


def pptx(slides: list[str], *, extra: dict[str, bytes] | None = None) -> bytes:
    ns = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
          'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
    rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        ids = "".join(f'<p:sldId id="{i}" r:id="r{i}"/>' for i in range(len(slides)))
        z.writestr("ppt/presentation.xml", f"<p:presentation {ns}><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>")
        z.writestr("ppt/_rels/presentation.xml.rels", f'<Relationships xmlns="{rel}">' + "".join(
            f'<Relationship Id="r{i}" Type="x/slide" Target="slides/s{i}.xml"/>' for i in range(len(slides))) + "</Relationships>")
        for i, title in enumerate(slides):
            z.writestr(f"ppt/slides/s{i}.xml", (
                f'<p:sld {ns}><p:sp><p:nvSpPr><p:nvPr><p:ph type="title"/></p:nvPr></p:nvSpPr><a:p><a:r><a:t>{title}</a:t></a:r></a:p></p:sp>'
                f"<p:sp><a:p><a:r><a:t>Point {i}</a:t></a:r></a:p></p:sp></p:sld>"))
            z.writestr(f"ppt/slides/_rels/s{i}.xml.rels",
                       f'<Relationships xmlns="{rel}"><Relationship Id="i" Type="x/image" Target="../media/p{i}.png"/></Relationships>')
            z.writestr(f"ppt/media/p{i}.png", PNG)
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


# ---- access ---------------------------------------------------------------- #
def test_another_user_cannot_see_or_touch_a_studio(ai):
    pid = make()
    say(pid)
    assert pid not in [s["project_id"] for s in other_client.get("/studio").json()]
    for method, path, body in [
        ("GET", "", None), ("POST", "/messages", {"text": "hi"}), ("PUT", "/plan", {"plan": PLAN}),
        ("POST", "/generate", None), ("POST", "/cancel", None), ("POST", "/recording", {"project_id": pid}),
    ]:
        assert other_client.request(method, f"/studio/{pid}{path}", json=body).status_code == 404, path
    r = other_client.post(f"/studio/{pid}/files", files={"file": ("a.png", PNG, "image/png")})
    assert r.status_code == 404
    assert anon.get(f"/studio/{pid}").status_code == 401


def test_cannot_borrow_screens_from_another_users_recording(ai):
    theirs = other_client.post("/projects", json={"name": "secret"}).json()["id"]
    assert client.post(f"/studio/{make()}/recording", json={"project_id": theirs}).status_code == 404


def test_deleting_the_project_deletes_the_studio(ai):
    pid = make()
    say(pid)
    assert client.delete(f"/projects/{pid}").status_code == 204
    with SessionLocal() as db:
        assert db.query(StudioProject).filter_by(project_id=pid).count() == 0


# ---- chat + cost ------------------------------------------------------------ #
def test_first_message_writes_a_storyboard_with_one_cheap_call(ai):
    pid = make()
    out = say(pid).json()
    assert [s["id"] for s in out["plan"]["scenes"]] == ["s1", "s2", "s3"]
    assert out["name"] == "Demo" and out["ai_calls"] == 1
    assert len(ai.prompts) == 1 and ai.models == ["anthropic/claude-sonnet-5.5"]


def test_a_change_sends_the_storyboard_not_the_chat_history(ai):
    pid = make()
    say(pid, "UNIQUE-FIRST-REQUEST")
    ai.answers = [{"reply": "ok", "ops": [{"op": "replace", "id": "s2", "scene": {"title": "New"}}]}]
    out = say(pid, "rename it").json()
    assert out["plan"]["scenes"][1]["title"] == "New"
    assert out["plan"]["scenes"][1]["points"] == ["A", "B"]  # untouched fields stay
    assert "UNIQUE-FIRST-REQUEST" not in ai.prompts[1]


def test_editing_and_generating_never_call_the_model(ai):
    pid = make()
    plan = say(pid).json()["plan"]
    plan["scenes"][0]["narration"] = "Hello."
    plan["theme_chosen"] = True
    assert client.put(f"/studio/{pid}/plan", json={"plan": plan}).json()["plan"]["scenes"][0]["narration"] == "Hello."
    assert client.post(f"/studio/{pid}/generate").json()["status"] == "queued"
    assert len(ai.prompts) == 1


@pytest.mark.parametrize("answer,code", [("not json", 502), (RateLimited("x"), 503), (ValueError("truncated"), 502),
                                         (RuntimeError("key sk-or-SECRET rejected"), 502), ({"scenes": []}, 502)])
def test_a_failed_ai_call_is_reported_without_details_and_changes_nothing(ai, answer, code):
    pid = make()
    ai.answers = [answer]
    r = say(pid)
    assert r.status_code == code and "SECRET" not in r.text
    now = client.get(f"/studio/{pid}").json()
    assert now["plan"] is None and now["messages"] == []


def test_a_change_cannot_empty_the_video(ai):
    pid = make()
    say(pid)
    ai.answers = [{"ops": [{"op": "delete", "id": f"s{i}"} for i in (1, 2, 3)]}]
    assert say(pid, "delete everything").status_code == 502
    assert len(client.get(f"/studio/{pid}").json()["plan"]["scenes"]) == 3


def test_without_a_key_the_users_own_text_becomes_scenes(ai, monkeypatch):
    monkeypatch.setattr(route, "has_llm", lambda: False)
    pid = make()
    out = say(pid, "First idea here.\n\nSecond idea here.").json()
    assert "First idea here." in [s["narration"] for s in out["plan"]["scenes"]]
    assert ai.prompts == [] and out["ai_calls"] == 0
    assert say(pid, "change it").status_code == 503


# ---- generating -------------------------------------------------------------- #
def test_nothing_changes_while_generating_and_a_dead_worker_does_not_block_forever(ai):
    pid = make()
    assert client.post(f"/studio/{pid}/generate").status_code == 422  # nothing to make yet
    plan = say(pid, "Make a video with a violet theme").json()["plan"]
    client.post(f"/studio/{pid}/generate")
    assert say(pid, "x").status_code == 409
    assert client.put(f"/studio/{pid}/plan", json={"plan": plan}).status_code == 409
    assert client.post(f"/studio/{pid}/generate").status_code == 409
    from datetime import datetime, timedelta, timezone
    set_status(pid, status="running", updated_at=datetime.now(timezone.utc) - timedelta(hours=1))
    assert client.post(f"/studio/{pid}/generate").status_code == 200


def test_cancel(ai):
    pid = make()
    say(pid)
    client.post(f"/studio/{pid}/generate")
    assert client.post(f"/studio/{pid}/cancel").json()["status"] == "idle"
    with SessionLocal() as db:  # so the worker drops the queued message
        assert db.query(StudioProject).filter_by(project_id=pid).one().run_token is None
    client.post(f"/studio/{pid}/generate")
    set_status(pid, status="running")
    assert client.post(f"/studio/{pid}/cancel").json()["status"] == "cancelling"


# ---- files ------------------------------------------------------------------- #
def test_attach_a_presentation(ai):
    pid = make()
    out = client.post(f"/studio/{pid}/files", files={"file": ("Deck.PPTX", pptx(["Intro", "Price"]))}).json()
    assert out["slides"] == 2 and [m["id"] for m in out["media"]] == ["img1", "img2"]
    ai.answers = [{"scenes": [{"type": "media", "media": "img2", "title": "P", "narration": "x"},
                              {"type": "media", "media": "img99", "title": "Q", "narration": "y"}]}]
    scenes = say(pid).json()["plan"]["scenes"]
    assert "Slide 2: Price - Point 1" in ai.prompts[0]
    assert scenes[0]["media"] == "img2"
    assert scenes[1]["type"] == "points" and "media" not in scenes[1]  # no such picture


@pytest.mark.parametrize("name,data", [("a.pptx", b"not a zip"), ("a.ppt", b"x"), ("a.svg", b"<svg onload=alert(1)>"),
                                       ("a.png", b"<html>"), ("a.pptx", b"PK\x05\x06" + b"\0" * 18)])
def test_unreadable_files_are_refused(ai, name, data):
    assert client.post(f"/studio/{make()}/files", files={"file": (name, data)}).status_code == 422


def test_pptx_refuses_xml_bombs_and_ignores_oversized_parts():
    bomb = b'<!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'
    with pytest.raises(BadPptx):
        read_pptx(io.BytesIO(pptx(["A"], extra={"ppt/slides/_rels/s0.xml.rels": bomb})))
    big = pptx(["A"], extra={"ppt/media/p0.png": PNG + b"\0" * 13_000_000})
    assert read_pptx(io.BytesIO(big))[0].images == []


# ---- the plan ---------------------------------------------------------------- #
def test_normalize_survives_anything():
    for junk in (None, [], "x", {"scenes": "x"}, {"scenes": [None, 1, {}, {"type": 5, "points": {"a": 1}}]},
                 {"scenes": [{"type": "compare", "rows": [["a"], "x", None]}, {"type": "stack", "items": ["x", None]}]}):
        studio.normalize_plan(junk)
    plan = studio.normalize_plan({"theme": "<x>", "voice_id": "../x", "scenes": [
        {"type": "points", "title": "x" * 999, "points": ["y" * 999] * 99, "narration": "z " * 9999}] * 99})
    sc = plan["scenes"][0]
    assert plan["theme"] == "tarento" and plan["voice_id"] == studio.DEFAULT_VOICE
    assert len(plan["scenes"]) == 40 and len(sc["title"]) == 60 and len(sc["points"]) == 4 and len(sc["narration"]) <= 600
    assert len({s["id"] for s in plan["scenes"]}) == 40


def test_inserting_a_scene_never_renumbers_the_others():
    plan = studio.normalize_plan(PLAN)
    new = studio.apply_ops(plan, [{"op": "insert", "after": "s1", "scene": {"id": "s2", "type": "hook", "lines": ["New"]}}], set())
    assert [s["id"] for s in new["scenes"]] == ["s1", "s4", "s2", "s3"]
    assert new["scenes"][2]["title"] == "Why"
    moved = studio.apply_ops(new, [{"op": "move", "id": "s3", "after": None}, {"op": "set", "theme": "violet"}, {"op": "x"}, 7], set())
    assert [s["id"] for s in moved["scenes"]] == ["s3", "s1", "s4", "s2"] and moved["theme"] == "violet"


def test_a_link_is_handed_to_the_worker_not_guessed_at(ai, monkeypatch):
    sent: list = []
    monkeypatch.setattr(route, "enqueue_studio_capture", lambda *a: sent.append(a))
    pid = make()
    out = say(pid, "Make a video of https://example.com/pricing.").json()
    assert out["status"] == "queued" and out["plan"] is None
    assert out["messages"][-1]["role"] == "user"
    assert sent[0][0] == pid and not ai.prompts  # nothing is written before the page is seen
    assert say(pid).status_code == 409


def test_find_urls_only_takes_links():
    text = "Use Node.js, mail a@www.corp.com, see (https://a.io/x?y=1), www.b.com and https://a.io/x?y=1."
    assert studio.find_urls(text) == ["https://a.io/x?y=1", "https://www.b.com"]


def test_recorded_screens_always_reach_the_video():
    plan = studio.normalize_plan(PLAN)
    got = studio.ensure_screens(plan, ["web1"])
    assert [s.get("media") for s in got["scenes"]] == [None, "web1", None]
    assert [s["id"] for s in got["scenes"]] == [s["id"] for s in plan["scenes"]]
    assert studio.ensure_screens(got, ["web1"]) == got


# ---- sites that need a sign-in ------------------------------------------------ #
@pytest.fixture
def box(monkeypatch):
    """Stands in for Redis, and records what is sent to the worker."""
    kept: dict = {}
    sent: list = []

    class Fake:
        def setex(self, k, ttl, v):
            kept[k] = v

        def getdel(self, k):
            return kept.pop(k, None)

        def delete(self, k):
            kept.pop(k, None)

    monkeypatch.setattr(route.onetime, "_client", Fake)
    monkeypatch.setattr(route, "enqueue_studio_capture", lambda *a: sent.append(a))
    return kept, sent


ASKING = {"host": "app.acme.test", "reason": "why", "text": "video of https://app.acme.test", "minutes": 2, "tries": 0}


def test_the_sign_in_reaches_the_worker_once_and_nothing_else(ai, box):
    kept, sent = box
    pid = make()
    set_status(pid, status="needs_login", login_json=ASKING)
    assert client.get(f"/studio/{pid}").json()["login"] == {"host": "app.acme.test", "reason": "why"}
    r = client.post(f"/studio/{pid}/login", json={"username": "SECRET-U", "password": "SECRET-P"})
    assert r.status_code == 200 and r.json()["status"] == "queued" and "SECRET" not in r.text
    assert sent[0][2:] == (ASKING["text"], 2, "login") and "SECRET" not in str(sent)
    assert "SECRET" not in str(kept)  # encrypted
    with SessionLocal() as db:
        row = db.query(StudioProject).filter_by(project_id=pid).one()
        assert "SECRET" not in str(vars(row)) and row.login_json["tries"] == 1
        token = row.run_token
    assert route.onetime.take(token) == {"username": "SECRET-U", "password": "SECRET-P"}
    assert route.onetime.take(token) is None


def test_continue_without_signing_in(ai, box):
    pid = make()
    set_status(pid, status="needs_login", login_json=ASKING)
    assert client.post(f"/studio/{pid}/login/skip").status_code == 200
    assert box[1][0][4] == "public" and not box[0]


def test_a_sign_in_is_only_taken_when_asked_for_and_only_from_the_owner(ai, box):
    pid = make()
    body = {"username": "u", "password": "p"}
    assert client.post(f"/studio/{pid}/login", json=body).status_code == 409
    set_status(pid, status="needs_login", login_json=ASKING)
    assert other_client.post(f"/studio/{pid}/login", json=body).status_code == 404
    assert other_client.post(f"/studio/{pid}/login/skip").status_code == 404
    assert not box[0] and not box[1]


def test_cancelling_discards_the_sign_in(ai, box):
    pid = make()
    set_status(pid, status="needs_login", login_json=ASKING)
    client.post(f"/studio/{pid}/login", json={"username": "u", "password": "p"})
    out = client.post(f"/studio/{pid}/cancel").json()
    assert out["status"] == "idle" and out["login"] is None and not box[0]


def test_a_password_typed_into_the_chat_is_refused_and_not_kept(ai):
    pid = make()
    r = say(pid, "Record https://a.test user: me password: Hunter2!!")
    assert r.status_code == 422 and "Hunter2" not in r.text and ai.prompts == []
    assert client.get(f"/studio/{pid}").json()["messages"] == []
    assert not studio.has_password("Secure Login: username and password, every login audited")


# ---- token + cost tracking ---------------------------------------------------- #
class _Answer:
    status_code = 200
    headers: dict = {}

    def __init__(self, content):
        self.content = content

    def raise_for_status(self):
        pass

    def json(self):
        return {"model": "anthropic/claude-sonnet-5.5",
                "usage": {"prompt_tokens": 2000, "completion_tokens": 1500, "cost": 0.019},
                "choices": [{"finish_reason": "stop", "message": {"content": self.content}}]}


@pytest.fixture
def provider(monkeypatch):
    """The real AI adapter over a fake OpenRouter."""
    import httpx

    from app.config import get_settings

    answers = [json.dumps(PLAN)]
    monkeypatch.setattr(get_settings(), "openrouter_api_key", "sk-or-test")
    monkeypatch.setattr(route, "enqueue_studio", lambda *_: None)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: _Answer(answers.pop(0)))
    return answers


def test_each_ai_call_is_recorded_with_what_it_cost(provider):
    pid = make()
    provider.append(json.dumps({"reply": "ok", "ops": []}))
    say(pid)
    out = say(pid, "Shorten the second scene").json()
    assert [(u["kind"], u["input"], u["output"], u["cost"]) for u in out["usage"]] == [
        ("storyboard", 2000, 1500, 0.019), ("change", 2000, 1500, 0.019)]
    assert out["usage_total"] == {"calls": 2, "input": 4000, "output": 3000, "cost": 0.038}
    assert [s["cost"] for s in client.get("/studio").json() if s["project_id"] == pid] == [0.038]


def test_an_unusable_answer_is_still_counted(provider):
    pid = make()
    provider[0] = "sorry"
    assert say(pid).status_code == 502
    assert client.get(f"/studio/{pid}").json()["usage_total"]["cost"] == 0.019


def test_unknown_prices_are_not_shown_as_a_total():
    assert studio.usage_total([{"input": 1, "output": 1, "cost": 0.1}, {"input": 1, "output": 1, "cost": None}])["cost"] is None
    assert studio.usage_total(None) == {"calls": 0, "input": 0, "output": 0, "cost": None}


@pytest.mark.parametrize("text,field,value", [
    ("Change the theme to pink", "theme", "blossom"), ("use the midnight theme please", "theme", "midnight"),
    ("switch voice to George", "voice_id", "bm_george"), ("Turn off the music.", "music", False), ("music on", "music", True)])
def test_a_setting_is_changed_without_ai(ai, text, field, value):
    pid = make()
    say(pid)
    out = say(pid, text).json()
    assert out["plan"][field] == value and out["ai_calls"] == 1 and len(ai.prompts) == 1


@pytest.mark.parametrize("text", ["make the pink scene shorter", "change the theme to something calmer", "use a voice that sounds older",
                                  "turn off the music scene and add a title", "change the title to pink", "make it pink and shorter"])
def test_anything_more_goes_to_the_model(text):
    assert studio.quick_change(text, studio.normalize_plan(PLAN)) is None


def test_menus_ids_and_bare_numbers_are_not_sent():
    menu = "Dashboard\nKeystore\nJane Doe"
    a, b, c = studio.useful_text([f"{menu}\nWelcome back\n245", f"{menu}\nRetry failed messages\nAGsWkbDcn2BkPrZSLFuWHfWxdTKa", "Keystore\nExpired 72 days ago"])
    assert a == "Dashboard\nKeystore\nJane Doe\nWelcome back"  # the menu once
    assert b == "Retry failed messages" and c == "Expired 72 days ago"
    assert studio.useful_text(["Only\npage here"]) == ["Only\npage here"]


def test_a_remark_after_the_json_does_not_waste_a_paid_answer(ai):
    ai.answers = [json.dumps(PLAN) + "\nHope you like it :} "]
    assert say(make()).status_code == 200


def test_the_model_is_told_to_think_little(monkeypatch):
    """Thinking is billed as output: unbounded, it used up the whole answer."""
    from app import llm
    from app.config import get_settings

    sent: list[dict] = []
    monkeypatch.setattr(get_settings(), "openrouter_api_key", "sk-or-test")
    monkeypatch.setattr(llm, "_openrouter", lambda payload, timeout: sent.append(payload) or {"message": {"content": json.dumps(PLAN)}})
    studio.ask_plan("x", [], [], 1)
    assert sent[0]["reasoning"] == {"effort": "low"}
    llm.complete("s", "p")
    assert "reasoning" not in sent[1]  # other features are unchanged


# ---- the look ---------------------------------------------------------------- #
def picture(rgb: tuple[int, int, int]) -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (320, 180), rgb).save(out, "PNG")
    return out.getvalue()


def attach(pid: str, data: bytes):
    return client.post(f"/studio/{pid}/files", files={"file": ("brand.png", data, "image/png")})


def test_the_look_is_asked_for_never_assumed(ai):
    ai.answers = [{**PLAN, "theme": "midnight"}]  # the model's pick is not the user's
    pid = make()
    out = say(pid).json()
    assert out["plan"]["theme_chosen"] is False and "Which look" in out["messages"][-1]["text"]
    assert client.post(f"/studio/{pid}/generate").status_code == 422


def test_a_picture_given_as_the_theme_colours_the_video_without_ai(ai, monkeypatch):
    drawn: list = []
    monkeypatch.setattr(route, "enqueue_studio", lambda *a: drawn.append(a))
    pid = make()
    say(pid)
    attach(pid, picture((200, 30, 40)))
    out = say(pid, "use this image for the theme").json()
    red = out["plan"]["palette"]["acc"]
    assert out["plan"]["theme"] == "custom" and out["plan"]["theme_chosen"] and not drawn
    assert int(red[1:3], 16) > int(red[5:7], 16) and len(ai.prompts) == 1
    set_status(pid, session_id="made")  # a video exists now: a new look redraws it
    attach(pid, picture((20, 60, 200)))
    out = say(pid, "change the theme as per this picture").json()
    assert out["plan"]["palette"]["acc"] != red and out["status"] == "queued" and drawn


def test_a_youtube_link_is_a_colour_reference_not_a_page_to_record(ai, monkeypatch):
    monkeypatch.setattr(route.studio_look, "youtube_stills", lambda _id: [picture((20, 150, 80))])
    monkeypatch.setattr(route, "enqueue_studio_capture", lambda *_: pytest.fail("recorded YouTube"))
    link = "https://www.youtube.com/watch?v=-tPZCQsQEqo&list=PLvr0s6&index=4"
    assert studio.find_urls(f"theme like {link}") == []
    pid = make()
    out = say(pid, f"theme reference {link}").json()
    assert out["plan"] is None and not ai.prompts and out["media"][0]["kind"] == "style"
    out = say(pid, "Make a video about our product").json()
    assert out["plan"]["theme"] == "custom" and out["plan"]["theme_chosen"]
    assert "ref1" not in ai.prompts[0]


def test_only_hex_colours_reach_the_scene_page():
    from app.studio_look import clean_palette, palette_from_images

    good = palette_from_images([picture((10, 10, 10))])
    assert clean_palette(good) == good
    assert clean_palette({**good, "acc": 'red"><script>'}) is None
    plan = studio.normalize_plan({"theme": "custom", "palette": {"acc": "x"}, "scenes": []})
    assert plan["theme"] == "tarento" and "palette" not in plan


@pytest.mark.parametrize("text", ["change the theme like in youtube vide", "use like this vide", "chnage thme like this"])
def test_a_theme_request_with_typos_needs_no_ai(text):
    assert studio.only_about_look(text)


def test_small_accents_on_a_dark_reference_are_not_lost_to_grey():
    from PIL import Image, ImageDraw

    from app.studio_look import palette_from_images

    img = Image.new("RGB", (320, 180), (31, 30, 32))
    draw = ImageDraw.Draw(img)
    draw.rectangle((20, 20, 80, 40), fill=(230, 50, 100))
    draw.rectangle((20, 60, 60, 76), fill=(30, 170, 130))
    out = io.BytesIO()
    img.save(out, "PNG")
    p = palette_from_images([out.getvalue()])
    rgb = lambda c: [int(c[i:i + 2], 16) for i in (1, 3, 5)]
    r, g, b = rgb(p["acc"])
    assert r > g + 60 and r > b
    r, g, b = rgb(p["cta"])
    assert g > r + 40
    assert max(rgb(p["d"][0])) - min(rgb(p["d"][0])) < 12


def test_the_model_is_never_handed_a_youtube_link(ai, monkeypatch):
    monkeypatch.setattr(route.studio_look, "youtube_stills", lambda _id: [picture((20, 150, 80))])
    pid = make()
    say(pid)
    ai.answers = [{"reply": "Shortened.", "ops": []}]
    say(pid, "shorten the opening and use https://youtu.be/-tPZCQsQEqo for colours")
    assert "youtu" not in ai.prompts[1].split("STORYBOARD")[0].lower()


# ---- variety and screenshots ------------------------------------------------- #
def test_the_model_sees_a_screenshot_only_when_the_message_is_about_it(ai, monkeypatch):
    seen: list = []

    def vision(system, parts, **_):
        seen.append(parts)
        return json.dumps({"reply": "Done.", "ops": [{"op": "insert", "after": "s1", "scene": {
            "type": "cards", "title": "Manual Reviews", "cards": [{"title": "Contracts"}] * 3}}]})

    monkeypatch.setattr(studio, "complete_vision", vision)
    pid = make()
    say(pid)
    attach(pid, picture((8, 28, 34)))
    assert len(attach(pid, picture((8, 28, 34))).json()["media"]) == 1  # same picture once
    out = say(pid, "add a card slide about what the screenshot shows").json()
    assert len(seen) == 1 and seen[0][1][:2] == b"\xff\xd8"
    assert out["plan"]["scenes"][1]["type"] == "cards"
    ai.answers = [{"reply": "ok", "ops": []}]
    say(pid, "make the opening shorter")
    assert len(seen) == 1


def test_each_new_video_gets_a_different_design_unless_one_is_asked_for(ai):
    ai.answers = [PLAN, PLAN, PLAN]
    first, second = say(make()).json()["plan"]["design"], say(make()).json()["plan"]["design"]
    assert first != second
    assert say(make(), "Make it in a bold design").json()["plan"]["design"] == "bold"


# ---- matching a reference's design ------------------------------------------- #
def test_slides_are_redesigned_like_the_reference_and_keep_their_narration(ai, monkeypatch):
    redrawn: list = []
    monkeypatch.setattr(route, "enqueue_studio", lambda *a: redrawn.append(a))
    pid = make()
    before = say(pid).json()["plan"]
    block = {"k": "panel", "x": 100, "y": 100, "w": 800, "h": 400, "fill": "acc", "text": "Hello"}
    monkeypatch.setattr(studio, "complete_vision", lambda *a, **k: json.dumps(
        {"reply": "Matched the grid.", "scenes": [{"id": s["id"], "bg": ["#101010"], "blocks": [block]}
                                                  for s in before["scenes"]]}))
    attach(pid, picture((90, 160, 40)))
    set_status(pid, session_id="made")
    out = say(pid, "update slide desing like image").json()
    scenes = out["plan"]["scenes"]
    assert [s["type"] for s in scenes] == ["layout"] * 3 and redrawn
    assert [(s["id"], s["narration"]) for s in scenes] == [(s["id"], s["narration"]) for s in before["scenes"]]


def test_layout_blocks_cannot_smuggle_styles():
    from app.studio_layout import clean_blocks

    got = clean_blocks([{"k": "panel", "x": 1e9, "fill": "red;}</style>", "color": "#fff000", "in": "x()",
                         "media": "../etc", "icon": "<svg>", "r": "9"}, {"k": "script"}], {"img1"})
    assert got == [{"k": "panel", "x": 1920, "y": 0, "w": 200, "h": 100, "r": 0, "at": 0, "in": "rise",
                    "color": "#fff000"}]


@pytest.mark.parametrize("text,wanted", [
    ("update slide desing like image", True), ("like screenshot need slide", True),
    ("same layout and animation as https://youtu.be/-tPZCQsQEqo", True), ("make it like the attached picture", True),
    ("add this screenshot to slide 3", False), ("change the theme like in youtube video", False),
    ("use this image for the theme", False), ("make the opening shorter", False)])
def test_when_a_message_asks_for_the_references_design(text, wanted):
    from app.studio_look import design_intent

    assert design_intent(text) is wanted
