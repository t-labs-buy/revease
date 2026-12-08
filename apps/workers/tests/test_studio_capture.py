"""AI Video links: what gets recorded, what the server refuses to open, and what
the chat gets back. No browser and no network."""

from __future__ import annotations

import asyncio

import pytest

from app.db import SessionLocal, init_db
from app.models import Project, StudioProject
from worker.pipeline import studio_capture
from worker.pipeline.webcapture import CaptureError, Section, _Guard, address_allowed, pick_links


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1",
                                "::ffff:127.0.0.1", "fd00::1", "0.0.0.0"])
def test_private_addresses_are_refused(ip):
    assert not address_allowed(ip)


def test_public_addresses_are_allowed():
    assert address_allowed("93.184.216.34")


def test_the_proxy_refuses_a_local_service():
    async def go() -> bytes:
        async with _Guard(allow_private=False) as guard:
            reader, writer = await asyncio.open_connection("127.0.0.1", int(guard.url.rsplit(":", 1)[1]))
            writer.write(b"GET http://localhost/secret HTTP/1.1\r\nHost: localhost\r\n\r\n")
            return await reader.read(100)

    assert b"403" in asyncio.run(go())


def test_only_matching_same_site_links_are_followed():
    links = [{"href": "https://a.io/pricing", "text": "Pricing"}, {"href": "https://b.io/pricing", "text": "Pricing"},
             {"href": "https://a.io/logout", "text": "pricing logout"}, {"href": "https://a.io/blog", "text": "Blog"},
             {"href": "https://a.io/#pricing", "text": "pricing"}]
    got = pick_links(links, "https://a.io/", "show the pricing of https://a.io", {"https://a.io"})
    assert got == ["https://a.io/pricing"]


def _studio() -> str:
    init_db()
    with SessionLocal() as db:
        project = Project(name="New AI video")
        db.add(project)
        db.flush()
        db.add(StudioProject(project_id=project.id, status="queued", run_token="t"))
        db.commit()
        return project.id


def _row(pid: str) -> StudioProject:
    with SessionLocal() as db:
        return db.query(StudioProject).filter_by(project_id=pid).one()


def test_recorded_screens_become_the_storyboard(monkeypatch):
    def fake(urls, request, out_dir, on_page, **_):
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "web1.mp4").write_bytes(b"v")
        (out_dir / "web1.jpg").write_bytes(b"j")
        return [Section(urls[0], "Acme - Home", "Acme helps teams ship faster", out_dir / "web1.mp4",
                        out_dir / "web1.jpg", 4.5)], []

    monkeypatch.setattr(studio_capture, "capture_pages", fake)
    monkeypatch.setattr(studio_capture, "has_llm", lambda: False)
    pid = _studio()
    studio_capture.run_studio_capture(pid, "t", "video of https://acme.test", 1.0)
    row = _row(pid)
    assert row.status == "idle"
    assert row.plan_json["scenes"][0]["media"] == "web1"
    assert row.media_json[0]["video_key"].endswith(".mp4")


def test_a_page_that_cannot_be_recorded_is_explained_not_invented(monkeypatch):
    def fail(*_, **__):
        raise CaptureError("https://acme.test: it did not load.")

    monkeypatch.setattr(studio_capture, "capture_pages", fail)
    pid = _studio()
    studio_capture.run_studio_capture(pid, "t", "video of https://acme.test", 1.0)
    row = _row(pid)
    assert row.status == "idle" and row.plan_json is None
    assert "did not load" in row.messages_json[-1]["text"]


# ---- pages behind a sign-in ------------------------------------------------- #
from worker.pipeline.weblogin import SignInNeeded, sign_in  # noqa: E402


def _capture_raising(monkeypatch, why: str, seen: dict | None = None):
    def fake(urls, request, out_dir, on_page, login=None, public_only=False):
        if seen is not None:
            seen.update(login=login, public_only=public_only)
        raise SignInNeeded("app.acme.test", why)

    monkeypatch.setattr(studio_capture, "capture_pages", fake)
    monkeypatch.setattr(studio_capture.studio, "ask_plan", lambda *a: pytest.fail("no AI call before the sign-in"))


def _set(pid: str, **values) -> None:
    with SessionLocal() as db:
        row = db.query(StudioProject).filter_by(project_id=pid).one()
        for k, v in values.items():
            setattr(row, k, v)
        db.commit()


def test_a_sign_in_page_asks_and_says_why(monkeypatch):
    _capture_raising(monkeypatch, "ask")
    pid = _studio()
    studio_capture.run_studio_capture(pid, "t", "video of https://app.acme.test", 2.0)
    row = _row(pid)
    assert row.status == "needs_login" and row.plan_json is None and not row.ai_calls
    assert row.login_json["host"] == "app.acme.test" and row.login_json["text"] == "video of https://app.acme.test"
    assert "username and password" in row.messages_json[-1]["text"]


def test_the_sign_in_is_used_for_the_site_the_user_was_shown(monkeypatch):
    seen: dict = {}
    _capture_raising(monkeypatch, "wrong", seen)
    monkeypatch.setattr(studio_capture.onetime, "take", lambda t: {"username": "u", "password": "p"} if t == "t" else None)
    pid = _studio()
    _set(pid, login_json={"host": "shown.test", "reason": "", "text": "x", "minutes": 1, "tries": 1})
    studio_capture.run_studio_capture(pid, "t", "https://app.acme.test", 1.0, "login")
    assert seen["login"] == {"username": "u", "password": "p", "host": "shown.test"}
    row = _row(pid)
    assert row.status == "needs_login" and row.login_json["tries"] == 1 and "password" not in row.login_json


@pytest.mark.parametrize("why,tries,says", [("wrong", 3, "avoid locking"), ("code", 1, "verification code"),
                                            ("provider", 1, "another site"), ("insecure", 0, "https")])
def test_it_stops_when_signing_in_cannot_work(monkeypatch, why, tries, says):
    _capture_raising(monkeypatch, why)
    pid = _studio()
    _set(pid, login_json={"host": "h", "reason": "", "text": "x", "minutes": 1, "tries": tries})
    studio_capture.run_studio_capture(pid, "t", "https://app.acme.test", 1.0)
    row = _row(pid)
    assert row.status == "idle" and row.login_json is None and says in row.messages_json[-1]["text"]


class _Page:
    """Just enough of a browser page for the checks made before typing."""

    def __init__(self, url, target="", explode=False):
        self.url, self.target, self.explode, self.typed = url, target, explode, []

    async def evaluate(self, *_):
        return {"user": True, "pass": True, "target": self.target}

    def on(self, *_):
        pass

    def locator(self, _):
        page = self

        class Box:
            async def fill(self, value, **_):
                if page.explode:
                    raise RuntimeError(f'fill("{value}") failed')
                page.typed.append(value)

        return Box()


@pytest.mark.parametrize("page,why", [(_Page("https://evil.test/login"), "provider"),
                                      (_Page("https://good.test/login", target="evil.test"), "provider"),
                                      (_Page("http://good.test/login"), "insecure")])
def test_the_password_is_only_typed_on_the_agreed_secure_site(page, why):
    with pytest.raises(SignInNeeded) as e:
        asyncio.run(sign_in(page, {"host": "good.test", "username": "u", "password": "p"}))
    assert e.value.why == why and page.typed == []


def test_a_browser_error_never_carries_the_password():
    import traceback

    secret = "-".join(["HID", "DEN"])  # assembled, so the traceback's own source lines don't contain it
    with pytest.raises(SignInNeeded) as e:
        asyncio.run(sign_in(_Page("https://good.test/login", explode=True),
                            {"host": "good.test", "username": secret, "password": secret}))
    assert secret not in "".join(traceback.format_exception(e.value))
