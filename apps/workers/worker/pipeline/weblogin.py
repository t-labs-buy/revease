"""Sign in to a site on the user's behalf, so its pages can be recorded.

Rules, because this types someone's password into a web page:

- Only on the host the user was shown and agreed to; a page that has moved to
  another host (or posts its form to one) is never given the password.
- Only over https, unless the server is set to allow private addresses (recording
  your own localhost).
- One attempt per request, and no exception here may carry what was typed:
  Playwright puts filled values in its error text, so every error is replaced.

Sites that ask for a code as well, or sign in through another provider, can't be
done this way; Auto Record (the extension, in the user's own browser) can.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from app.config import get_settings


class SignInNeeded(Exception):
    """Recording must stop and ask. `why`: ask | wrong | code | provider | insecure."""

    def __init__(self, host: str, why: str = "ask"):
        super().__init__(f"{why}: {host}")
        self.host, self.why = host, why


# '' | 'password' (a sign-in form) | 'user' (asks for the name first) | 'code'.
# Two password boxes are a sign-up or change-password form, not a sign-in.
_STATE = r"""() => {
  const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e); return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none' && !e.disabled; };
  const boxes = [...document.querySelectorAll('input')].filter(vis);
  const pass = boxes.filter(e => e.type === 'password');
  if (pass.length === 1) return 'password';
  if (pass.length) return '';
  if (boxes.some(e => e.autocomplete === 'one-time-code') || (boxes.length && boxes.length < 9 && /verification code|one-time (code|password)|two-factor|2-step|authenticator app/i.test(document.body.innerText.slice(0, 3000)))) return 'code';
  const names = boxes.filter(e => ['email', 'text', 'tel'].includes(e.type));
  const loginish = /(^|[.\/_-])(log-?in|sign-?in|signon|sso|oauth2?|auth|accounts?)([.\/_?-]|$)/i.test(location.hostname + location.pathname);
  return loginish && names.length === 1 && document.body.innerText.length < 1500 ? 'user' : '';
}"""

# Mark the boxes to fill; say which host a plain form would send them to.
_MARK = r"""() => {
  const vis = e => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1 && !e.disabled; };
  const boxes = [...document.querySelectorAll('input')].filter(vis);
  const pass = boxes.find(e => e.type === 'password');
  const named = boxes.filter(e => ['email', 'text', 'tel'].includes(e.type) && (!pass || !pass.form || e.form === pass.form));
  const before = pass ? named.filter(e => e.compareDocumentPosition(pass) & 4) : named;
  const user = before.find(e => /user|email|login/i.test(e.autocomplete + e.name + e.id + e.type)) || before[before.length - 1];
  document.querySelectorAll('[data-revease]').forEach(e => e.removeAttribute('data-revease'));
  if (user) user.dataset.revease = 'user';
  if (pass) pass.dataset.revease = 'pass';
  const form = (pass || user || {}).form;
  return {user: !!user, pass: !!pass, target: form && form.getAttribute('action') ? new URL(form.action, location.href).hostname : ''};
}"""


async def login_state(page: Any) -> str:
    try:
        return await page.evaluate(_STATE)
    except Exception:  # mid-navigation
        return ""


def _host(page: Any) -> str:
    return urlsplit(page.url).hostname or ""


async def _wait_state(page: Any, wanted, seconds: float) -> str:
    state = ""
    for _ in range(int(seconds * 2)):
        await page.wait_for_timeout(500)
        state = await login_state(page)
        if wanted(state):
            break
    return state


async def sign_in(page: Any, login: dict[str, str]) -> None:
    """Sign in on the page now open. Returns when inside; else SignInNeeded."""
    host = login["host"]
    try:
        await _sign_in(page, host, login["username"], login["password"])
    except SignInNeeded:
        raise
    except Exception:
        # `from None`, and nothing logged: the original error may quote the password
        raise SignInNeeded(host, "wrong") from None


async def _check_place(page: Any, host: str) -> dict:
    if _host(page) != host:
        raise SignInNeeded(_host(page) or host, "provider")
    if urlsplit(page.url).scheme != "https" and not get_settings().studio_allow_private_urls:
        raise SignInNeeded(host, "insecure")
    marks = await page.evaluate(_MARK)
    if marks["target"] and marks["target"] != host:
        raise SignInNeeded(marks["target"], "provider")
    return marks


async def _sign_in(page: Any, host: str, username: str, password: str) -> None:
    marks = await _check_place(page, host)
    if not marks["pass"]:  # asks for the name first
        if not marks["user"]:
            raise SignInNeeded(host, "provider")
        await page.locator("[data-revease=user]").fill(username, timeout=5000)
        await page.locator("[data-revease=user]").press("Enter")
        await _wait_state(page, lambda s: s == "password", 10)
        marks = await _check_place(page, host)  # it may have handed over to a provider
        if not marks["pass"]:
            raise SignInNeeded(host, "wrong")
    elif marks["user"]:
        await page.locator("[data-revease=user]").fill(username, timeout=5000)
    posts: list[str] = []
    page.on("request", lambda r: posts.append(r.method) if r.method == "POST" else None)
    await page.locator("[data-revease=pass]").fill(password, timeout=5000)
    await page.locator("[data-revease=pass]").press("Enter")
    inside = lambda s: s in ("", "code")  # noqa: E731
    state = await _wait_state(page, inside, 3)
    if state == "password" and not posts and _host(page) == host:  # Enter did nothing
        button = page.locator("button[type=submit], input[type=submit], button:has-text('Sign in'), button:has-text('Log in')")
        if await button.count():
            await button.first.click(timeout=3000)
    if not inside(state):
        state = await _wait_state(page, inside, 15)
    if state == "code":
        raise SignInNeeded(host, "code")
    if state:
        raise SignInNeeded(host, "wrong")
    try:
        await page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    await page.wait_for_timeout(1000)
    if await login_state(page) == "code":
        raise SignInNeeded(host, "code")
