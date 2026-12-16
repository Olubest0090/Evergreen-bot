"""
In-game accept for Politics & War applicants.

Order of attempts:
  1) API v3 mutation assignAlliancePosition (what Locutus /nation set rank uses).
     Needs env PNW_API_KEY = API key of a nation in this alliance that has the
     Accept Applicants permission (e.g. the leader's key), and
     PNW_BOT_KEY = your verified bot key (sent as X-Bot-Key).
  2) Fallback: log in to the website and click "Make Member" on the alliance
     control panel (needs PNW_EMAIL / PNW_PASSWORD of a nation with that perm).

Always returns (ok, message) so the Discord /accept flow continues either way.
"""

from __future__ import annotations

import asyncio
import os
import re
from typing import TYPE_CHECKING, Optional
from urllib.parse import urljoin

import aiohttp

if TYPE_CHECKING:
    from utils.pw_api import PWApiClient

PW_BASE = "https://politicsandwar.com"
PW_GRAPHQL = "https://api.politicsandwar.com/graphql"
MEMBER_POSITIONS = {"MEMBER", "OFFICER", "HEIR", "LEADER"}
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

# One web login/accept at a time.
_lock = asyncio.Lock()


def _alerts(soup) -> str:
    out = []
    for el in soup.select(".alert"):
        text = el.get_text(" ", strip=True)
        if text and not text.startswith("Player Advertisement by "):
            out.append(text)
    return " | ".join(out)


def _find_accept_href(html: str, nation_id: int) -> Optional[str]:
    """Find the 'Make Member' link that belongs to this nation's application."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    this_nation = re.compile(rf"nation/id={nation_id}(?!\d)")
    any_nation = re.compile(r"nation/id=(\d+)")

    for img in soup.select('img[title="Make Member"]'):
        a = img.find_parent("a")
        if a is None or not a.get("href"):
            continue

        holder = a.parent
        sib = holder.find_next_sibling() if holder is not None else None
        sib2 = sib.find_next_sibling() if sib is not None else None
        if sib2 is not None and this_nation.search(str(sib2)):
            return a["href"]

        node = a.parent
        for _ in range(6):
            if node is None:
                break
            ids = set(any_nation.findall(str(node)))
            if ids:
                if ids == {str(nation_id)}:
                    return a["href"]
                break
            node = node.parent
    return None


async def _nation_position(pw_client: "PWApiClient", nation_id: int):
    try:
        nation = await pw_client.get_nation(nation_id)
    except Exception:
        return None, 0
    if not nation:
        return None, 0
    pos = (nation.get("alliance_position") or "").upper()
    try:
        aid = int(nation.get("alliance_id") or 0)
    except (TypeError, ValueError):
        aid = 0
    return pos, aid


async def _accept_via_api(nation_id: int) -> Optional[tuple[bool, str]]:
    """Locutus-style: assignAlliancePosition(default_position: MEMBER).
    Returns None if PNW_API_KEY is not set."""
    key = os.environ.get("PNW_API_KEY", "").strip()
    bot_key = os.environ.get("PNW_BOT_KEY", "").strip()
    if not key:
        return None
    headers = {"X-Api-Key": key}
    if bot_key:
        headers["X-Bot-Key"] = bot_key
    query = (
        "mutation { assignAlliancePosition("
        f"id: {int(nation_id)}, default_position: MEMBER) {{ id }} }}"
    )
    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as s:
            async with s.post(
                f"{PW_GRAPHQL}?api_key={key}", json={"query": query}
            ) as r:
                data = await r.json(content_type=None)
    except asyncio.TimeoutError:
        return False, "API accept timed out"
    except Exception as e:
        return False, f"API accept error: {e}"
    errs = data.get("errors") if isinstance(data, dict) else None
    if errs:
        msg = (errs[0].get("message") or "unknown error")[:200]
        return False, f"API accept refused: {msg}"
    return True, "Accepted in-game via API"


async def accept_applicant(
    pw_client: "PWApiClient",
    session: aiohttp.ClientSession,  # unused; kept so callers don't change
    alliance_id: int,
    nation_id: int,
) -> tuple[bool, str]:
    """Promote nation_id from APPLICANT to MEMBER in alliance_id."""
    pos, aid = await _nation_position(pw_client, nation_id)
    if pos in MEMBER_POSITIONS and aid == int(alliance_id):
        return True, f"Nation is already {pos} in alliance"
    if pos is not None and aid != int(alliance_id):
        return False, (
            f"Nation is not in alliance {alliance_id} (it's in {aid or 'none'}). "
            "They need to apply to the alliance in-game first."
        )

    api_note = ""
    res = await _accept_via_api(nation_id)
    if res is not None:
        ok, msg = res
        if ok:
            await asyncio.sleep(2)
            pos2, aid2 = await _nation_position(pw_client, nation_id)
            if pos2 in MEMBER_POSITIONS and aid2 == int(alliance_id):
                return True, f"{msg} (now {pos2})"
            return True, f"{msg} (API may take a minute to update)"
        api_note = msg + " | "

    ok, msg = await _accept_via_web(pw_client, alliance_id, nation_id)
    return ok, (api_note + msg if not ok else msg)


async def _accept_via_web(
    pw_client: "PWApiClient", alliance_id: int, nation_id: int
) -> tuple[bool, str]:
    email = os.environ.get("PNW_EMAIL", "").strip()
    password = os.environ.get("PNW_PASSWORD", "").strip()
    if not email or not password:
        return False, (
            "Set PNW_API_KEY (leader key) in .env, or PNW_EMAIL / PNW_PASSWORD. "
            "Or accept them on politicsandwar.com (alliance control panel)."
        )

    async with _lock:
        timeout = aiohttp.ClientTimeout(total=30)
        jar = aiohttp.CookieJar(unsafe=True)
        headers = {"User-Agent": _UA}
        try:
            async with aiohttp.ClientSession(
                cookie_jar=jar, timeout=timeout, headers=headers
            ) as web:
                async with web.post(
                    f"{PW_BASE}/login/",
                    data={
                        "email": email,
                        "password": password,
                        "loginform": "Login",
                        "rememberme": "1",
                    },
                ) as resp:
                    body = await resp.text()
                if "/human/" in body:
                    return False, f"Captcha required on login: {PW_BASE}/human/"
                if "Login Successful" not in body:
                    return False, "P&W web login failed (check PNW_EMAIL / PNW_PASSWORD)"

                acp = f"{PW_BASE}/alliance/id={alliance_id}&display=acp"
                async with web.get(acp) as resp:
                    html = await resp.text()
                if "/human/" in html:
                    return False, f"Captcha required: {PW_BASE}/human/"
                if "<!--Logged Out-->" in html:
                    return False, "P&W session was logged out right after login"

                href = _find_accept_href(html, nation_id)
                if not href:
                    print(
                        f"[pw_accept] no Make Member link for nation {nation_id}; "
                        f"panel length={len(html)}"
                    )
                    return False, (
                        "No pending application for this nation on the alliance panel. "
                        "Either the PNW_EMAIL account is not in this alliance / lacks "
                        "Accept Applicants permission, or they haven't applied yet."
                    )

                async with web.get(urljoin(PW_BASE + "/", href)) as resp:
                    result_html = await resp.text()
        except asyncio.TimeoutError:
            return False, "P&W website timed out while accepting"
        except aiohttp.ClientError as e:
            return False, f"P&W website error: {e}"

    from bs4 import BeautifulSoup

    alert = _alerts(BeautifulSoup(result_html, "html.parser"))

    await asyncio.sleep(2)
    pos, aid = await _nation_position(pw_client, nation_id)
    if pos in MEMBER_POSITIONS and aid == int(alliance_id):
        return True, f"Accepted in-game (now {pos})" + (f" - {alert[:150]}" if alert else "")
    if alert and "error" not in alert.lower() and "cannot" not in alert.lower():
        return True, f"Accept sent: {alert[:200]} (API may take a minute to update)"
    return False, f"Accept clicked but not confirmed: {alert[:200] or 'no message from P&W'}"
