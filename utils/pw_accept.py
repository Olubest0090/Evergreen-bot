"""
In-game accept for Politics & War applicants.

Why this isn't GraphQL: P&W's API v3 has no mutation for accepting an
applicant or assigning an alliance position, so the old GraphQL attempts
always ended in "no matching GraphQL mutation". Locutus does this by logging
in to the website as a leader/officer account and using the alliance control
panel (display=acp). This module does the same.

Requires env:
    PNW_EMAIL     - login email of a nation that can accept applicants
    PNW_PASSWORD  - its password
(Use a dedicated leader/officer account with the Accept Applicants permission.)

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

        # Layout used by Locutus: the nation link sits two siblings after
        # the element that holds the button.
        holder = a.parent
        sib = holder.find_next_sibling() if holder is not None else None
        sib2 = sib.find_next_sibling() if sib is not None else None
        if sib2 is not None and this_nation.search(str(sib2)):
            return a["href"]

        # Fallback: climb until an ancestor mentions a nation. Accept only if
        # it mentions exactly one nation and that nation is ours.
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


async def accept_applicant(
    pw_client: "PWApiClient",
    session: aiohttp.ClientSession,  # unused; kept so callers don't change
    alliance_id: int,
    nation_id: int,
) -> tuple[bool, str]:
    """Promote nation_id from APPLICANT to MEMBER in alliance_id."""
    email = os.environ.get("PNW_EMAIL", "").strip()
    password = os.environ.get("PNW_PASSWORD", "").strip()
    if not email or not password:
        return False, (
            "PNW_EMAIL / PNW_PASSWORD not set, so I can't accept in-game. "
            "Accept them on politicsandwar.com (alliance control panel)."
        )

    # Pre-check via API
    pos, aid = await _nation_position(pw_client, nation_id)
    if pos in MEMBER_POSITIONS and aid == int(alliance_id):
        return True, f"Nation is already {pos} in alliance"
    if pos is not None and aid != int(alliance_id):
        return False, (
            f"Nation is not in alliance {alliance_id} (it's in {aid or 'none'}). "
            "They need to apply to the alliance in-game first."
        )

    async with _lock:
        timeout = aiohttp.ClientTimeout(total=30)
        jar = aiohttp.CookieJar(unsafe=True)
        headers = {"User-Agent": _UA}
        try:
            async with aiohttp.ClientSession(
                cookie_jar=jar, timeout=timeout, headers=headers
            ) as web:
                # 1) Login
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

                # 2) Alliance control panel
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

                # 3) Click accept
                async with web.get(urljoin(PW_BASE + "/", href)) as resp:
                    result_html = await resp.text()
        except asyncio.TimeoutError:
            return False, "P&W website timed out while accepting"
        except aiohttp.ClientError as e:
            return False, f"P&W website error: {e}"

    from bs4 import BeautifulSoup

    alert = _alerts(BeautifulSoup(result_html, "html.parser"))

    # 4) Verify through the API (may lag a moment)
    await asyncio.sleep(2)
    pos, aid = await _nation_position(pw_client, nation_id)
    if pos in MEMBER_POSITIONS and aid == int(alliance_id):
        return True, f"Accepted in-game (now {pos})" + (f" - {alert[:150]}" if alert else "")
    if alert and "error" not in alert.lower() and "cannot" not in alert.lower():
        return True, f"Accept sent: {alert[:200]} (API may take a minute to update)"
    return False, f"Accept clicked but not confirmed: {alert[:200] or 'no message from P&W'}"
