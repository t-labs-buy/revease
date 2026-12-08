"""Record the web pages a chat message links to, so an AI Video shows the real
site instead of slides about its address.

Each page is scrolled in headless Chrome and saved as short clips (one per
screenful), plus its text for the storyboard writer. Besides the links given, a
few same-site pages whose link text matches the request are visited. A link is only
ever opened, never clicked, and nothing is typed except a sign-in the user gave for
that site (weblogin.py), so recording does not change anything on it. A linked page
that wants a sign-in stops the recording with SignInNeeded, before anything is filmed.

**The URL comes from a user and the browser runs on our server**, so all of the
browser's traffic goes through `_Guard`, a small proxy that refuses private,
loopback and link-local addresses and connects to the very address it checked.
Checking only the typed URL would miss redirects, sub-resources and DNS
rebinding. `REFRACT_STUDIO_ALLOW_PRIVATE_URLS=true` lifts the rule, for
recording your own intranet or localhost on a machine you trust.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag, urlsplit

from app.config import get_settings
from app.studio import useful_text
from worker.pipeline.media import FFmpegError
from worker.pipeline.progress import Cancelled, check_cancelled
from worker.pipeline.studio_render import CLIP_FPS, _launch
from worker.pipeline.weblogin import SignInNeeded, login_state, sign_in

VIEW_W, VIEW_H = 1440, 810
SCALE = 1.2  # 1728px wide frames, what the scene's window shows
HOLD_S, SCROLL_S = 1.5, 3.0  # each clip: look, then scroll on
FIRST_SECTIONS, MORE_SECTIONS = 4, 2  # screenfuls of the linked page / of a followed one
MAX_SECTIONS = 10
MAX_FOLLOW = 3
# Signed in, the interest is in the app's pages rather than one long page.
INSIDE_FOLLOW, INSIDE_SECTIONS = 10, 14
NAV_TIMEOUT_MS = 30_000
TEXT_PER_SECTION = 900  # sent to the model, after menus and other repeats are removed
TEXT_READ = 4000

_UNSAFE_LINK = re.compile(r"log-?out|sign-?out|delete|remove|unsubscribe|download|\.(pdf|zip|exe|dmg)$", re.I)
_STOP = set("this that with from your about make video show page site website using into their them then "
            "will should would could please explain create record link here what when which have more".split())


class CaptureError(Exception):
    """No page could be recorded; the message is safe to show the user."""


@dataclass
class Section:
    url: str
    label: str  # page title and the heading on screen
    text: str  # what is visible there
    video: Path
    thumb: Path
    seconds: float


# --------------------------------------------------------------------------- #
# network guard
# --------------------------------------------------------------------------- #
def address_allowed(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split("%")[0])
    addr = getattr(addr, "ipv4_mapped", None) or addr
    return addr.is_global and not addr.is_multicast


class _Guard:
    """An HTTP/HTTPS forward proxy on 127.0.0.1 that only reaches public hosts."""

    def __init__(self, allow_private: bool):
        self.allow_private = allow_private
        self.blocked: set[str] = set()
        self._tasks: set[asyncio.Task] = set()

    async def __aenter__(self) -> "_Guard":
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.server.close()
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _open(self, host: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=1)  # SOCK_STREAM
        ips = [i[4][0] for i in infos]
        if not self.allow_private and (port not in (80, 443) or not all(map(address_allowed, ips))):
            self.blocked.add(host)
            raise PermissionError(host)
        for ip in ips[:-1]:
            try:
                return await asyncio.wait_for(asyncio.open_connection(ip, port), 8)
            except (OSError, TimeoutError):
                continue
        return await asyncio.wait_for(asyncio.open_connection(ips[-1], port), 8)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._tasks.add(task)
        upstream = None
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method, target, version = lines[0].split(" ", 2)
            parts = urlsplit(f"//{target}" if method == "CONNECT" else target)
            up_reader, upstream = await self._open(parts.hostname or "", parts.port or (443 if method == "CONNECT" else 80))
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:  # one request per connection, so the next one is checked too
                path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                keep = [h for h in lines[1:] if h and not h.lower().startswith(("proxy-", "connection:"))]
                upstream.write("\r\n".join([f"{method} {path} {version}", *keep, "Connection: close", "", ""]).encode("latin-1"))
            await asyncio.gather(_pipe(reader, upstream), _pipe(up_reader, writer))
        except PermissionError:
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        except asyncio.CancelledError:
            pass
        finally:
            for w in (writer, upstream):
                if w is not None:
                    w.close()
            self._tasks.discard(task)


async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
    try:
        while data := await src.read(65536):
            dst.write(data)
            await dst.drain()
    except OSError:
        pass
    finally:
        dst.close()


# --------------------------------------------------------------------------- #
# which pages
# --------------------------------------------------------------------------- #
def pick_links(links: list[dict[str, str]], page_url: str, request: str, skip: set[str],
               limit: int = MAX_FOLLOW) -> list[str]:
    """Same-site pages whose link text or path shares words with the request,
    best match first. Pure."""
    words = {w for w in re.findall(r"[a-z]{4,}", re.sub(r"https?://\S+|www\.\S+", " ", request.lower()))} - _STOP
    here = urlsplit(page_url)
    scored: dict[str, int] = {}
    for link in links:
        url = urldefrag(link.get("href") or "")[0]
        p = urlsplit(url)
        if (p.scheme, p.netloc) != (here.scheme, here.netloc) or url.rstrip("/") in skip or p.query:
            continue
        if _UNSAFE_LINK.search(url) or _UNSAFE_LINK.search(link.get("text") or ""):
            continue
        hay = f"{link.get('text') or ''} {p.path}".lower()
        score = sum(w.rstrip("s") in hay for w in words)
        if score:
            scored[url] = max(score, scored.get(url, 0))
    return sorted(scored, key=lambda u: -scored[u])[:limit]


# --------------------------------------------------------------------------- #
# recording
# --------------------------------------------------------------------------- #
_INFO = """() => ({
  title: document.title,
  height: Math.max(document.body ? document.body.scrollHeight : 0, document.documentElement.scrollHeight),
  links: [...document.querySelectorAll('a[href]')].slice(0, 400).map(a => ({href: a.href, text: (a.innerText || '').trim().slice(0, 80)})),
})"""

# The text and first heading inside the screenful that starts at the current scroll.
_VISIBLE = """() => {
  const out = [], seen = new Set(); let heading = '';
  for (const el of document.querySelectorAll('h1,h2,h3,h4,p,li,td,th,button,label,figcaption,blockquote,a,span,div')) {
    const own = [...el.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim();
    const t = (/^H[1-4]$|^(P|LI)$/.test(el.tagName) ? el.innerText : own) || '';
    const r = el.getBoundingClientRect();
    if (t.trim().length < 3 || r.bottom < 0 || r.top > innerHeight || !r.width || !r.height) continue;
    const s = t.replace(/\\s+/g, ' ').trim();
    if (!heading && /^H[1-3]$/.test(el.tagName)) heading = s;
    if (!seen.has(s)) { seen.add(s); out.push(s); }
  }
  return {heading, text: out.join('\\n')};
}"""


def _encode(frames: list[bytes], out: Path) -> None:
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(CLIP_FPS), "-c:v", "mjpeg", "-i", "-",
         "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2:in_range=full:out_range=tv,format=yuv420p",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", str(get_settings().media_threads),
         "-movflags", "+faststart", str(out)],
        input=b"".join(frames), capture_output=True,
    )
    if proc.returncode != 0:
        raise FFmpegError(proc.stderr.decode(errors="replace").strip()[-300:] or "ffmpeg failed")


async def _shot(page: Any) -> bytes:
    return await page.screenshot(type="jpeg", quality=90)


async def _open(page: Any, url: str) -> None:
    response = await page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
    if response is not None and response.status >= 400:
        raise CaptureError(f"the site answered with error {response.status}")
    try:
        await page.wait_for_load_state("networkidle", timeout=6000)
    except Exception:  # pages that never go quiet are still worth filming
        pass
    await page.wait_for_timeout(1000)


async def _get_inside(page: Any, url: str, login: dict[str, str] | None) -> None:
    """`url` is open and wants a sign-in: do it, and end up on the page asked for."""
    if login is None:
        raise SignInNeeded(urlsplit(page.url).hostname or urlsplit(url).hostname or url)
    await sign_in(page, login)
    wanted = urlsplit(url).path.rstrip("/")
    if wanted and wanted != urlsplit(page.url).path.rstrip("/") and not re.search(r"log-?in|sign-?in", wanted, re.I):
        await _open(page, url)
        if await login_state(page):  # an app that forgets the sign-in on reload
            await sign_in(page, login)


async def _film(page: Any, url: str, limit: int, out_dir: Path, start: int) -> tuple[list[Section], dict]:
    """Film the open page a screenful at a time."""
    info = await page.evaluate(_INFO)
    title = " ".join((info["title"] or urlsplit(url).netloc).split())[:60]
    step = VIEW_H * 0.85
    count = max(1, min(limit, 1 + int(max(0, info["height"] - VIEW_H) // step)))
    sections: list[Section] = []
    for i in range(count):
        check_cancelled()
        top = i * step
        await page.evaluate("y => window.scrollTo({top: y, behavior: 'instant'})", top)
        await page.wait_for_timeout(700)  # let reveal-on-scroll animations finish
        seen = await page.evaluate(_VISIBLE)
        still = await _shot(page)
        frames = [still] * round(HOLD_S * CLIP_FPS)
        travel = max(0.0, min(step, info["height"] - VIEW_H - top))
        n = round(SCROLL_S * CLIP_FPS)
        for k in range(1, n + 1):
            if travel:
                t = k / n
                await page.evaluate("y => window.scrollTo({top: y, behavior: 'instant'})",
                                    top + travel * t * t * (3 - 2 * t))
                frames.append(await _shot(page))
            else:
                frames.append(still)
        name = f"web{start + i}"
        video, thumb = out_dir / f"{name}.mp4", out_dir / f"{name}.jpg"
        thumb.write_bytes(still)
        _encode(frames, video)
        label = f"{title} - {seen['heading'][:60]}" if seen["heading"] else f"{title} - screen {i + 1}"
        sections.append(Section(url, label, seen["text"][:TEXT_READ], video, thumb, len(frames) / CLIP_FPS))
    return sections, info


async def _capture(urls: list[str], request: str, out_dir: Path, on_page: Callable[[str], None],
                   login: dict[str, str] | None, public_only: bool) -> tuple[list[Section], list[str]]:
    from playwright.async_api import async_playwright

    sections: list[Section] = []
    notes: list[str] = []
    async with _Guard(get_settings().studio_allow_private_urls) as guard, async_playwright() as pw:
        browser = await _launch(
            pw, proxy={"server": guard.url, "bypass": "<-loopback>"},
            extra_args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic"],
        )
        try:
            ctx = await browser.new_context(viewport={"width": VIEW_W, "height": VIEW_H}, device_scale_factor=SCALE,
                                            service_workers="block", accept_downloads=False)
            page = await ctx.new_page()
            queue = [(u, FIRST_SECTIONS) for u in urls]
            done: set[str] = {u.rstrip("/") for u in urls}
            followed, inside, most = False, False, MAX_SECTIONS
            while queue and len(sections) < most:
                url, limit = queue.pop(0)
                host = urlsplit(url).netloc
                on_page(host + urlsplit(url).path.rstrip("/"))
                try:
                    await _open(page, url)
                    if state := await login_state(page):
                        if url not in urls:  # a page we only thought might help
                            continue
                        if public_only:
                            notes.append(f"{url} asks for a sign-in, so only what is public there was recorded.")
                        elif state == "code":
                            raise SignInNeeded(urlsplit(page.url).hostname or host, "code")
                        else:
                            await _get_inside(page, url, login)
                            inside, most = True, INSIDE_SECTIONS
                    got, info = await _film(page, url, min(limit, most - len(sections)), out_dir, len(sections) + 1)
                except CaptureError as e:
                    notes.append(f"{url}: {e}.")
                    continue
                except (Cancelled, FFmpegError, SignInNeeded):
                    raise
                except Exception:
                    why = ("it is on a private network, which this server may not open"
                           if urlsplit(url).hostname in guard.blocked else "it did not load")
                    notes.append(f"{url}: {why}.")
                    continue
                sections += got
                if not followed:
                    followed = True
                    links = pick_links(info["links"], page.url, request, done, INSIDE_FOLLOW if inside else MAX_FOLLOW)
                    queue += [(u, 1 if inside else MORE_SECTIONS) for u in links]
        finally:
            await browser.close()
    for s, text in zip(sections, useful_text([s.text for s in sections])):
        s.text = text[:TEXT_PER_SECTION]
    return sections, notes


def capture_pages(urls: list[str], request: str, out_dir: Path, on_page: Callable[[str], None],
                  login: dict[str, str] | None = None, public_only: bool = False) -> tuple[list[Section], list[str]]:
    """Film the linked pages: (clips, things the user should know). `login` is a
    {host, username, password} to use if a page asks; `public_only` films whatever
    shows without one. Raises SignInNeeded when a sign-in must be asked for, and
    CaptureError when nothing at all could be recorded."""
    out_dir.mkdir(parents=True, exist_ok=True)
    sections, notes = asyncio.run(_capture(urls, request, out_dir, on_page, login, public_only))
    if not sections:
        raise CaptureError(" ".join(notes) or "The page could not be recorded.")
    return sections, notes
