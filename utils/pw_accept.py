"""
Best-effort in-game accept / set-rank for Politics & War.

Uses the bot PNW_API_KEY (must be alliance leader or a position with
ACCEPT_APPLICANTS). Tries GraphQL mutations first, then a form-style
fallback used by community tools. Always returns a (ok, message) tuple
so Discord flow can continue even if in-game accept fails.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import aiohttp

if TYPE_CHECKING:
    from utils.pw_api import PWApiClient

PW_API_URL = "https://api.politicsandwar.com/graphql"
# Classic alliance control form (still used by some tools when GraphQL
# mutations are unavailable for the key).
FORM_ACCEPT_URL = "https://politicsandwar.com/alliance/id={alliance_id}"


async def accept_applicant(
    pw_client: "PWApiClient",
    session: aiohttp.ClientSession,
    alliance_id: int,
    nation_id: int,
) -> tuple[bool, str]:
    """
    Promote nation_id to MEMBER in alliance_id.
    Returns (success, human message).
    """
    api_key = os.environ.get("PNW_API_KEY", "").strip()
    if not api_key:
        return False, "PNW_API_KEY is not set"

    # 1) GraphQL: try common mutation names used by community clients
    mutations = [
        (
            "mutation($id: Int!) { assignAlliancePosition(id: $id, position: MEMBER) { id alliance_position } }",
            {"id": nation_id},
        ),
        (
            "mutation($nation_id: Int!) { acceptApplicant(nation_id: $nation_id) { id alliance_position } }",
            {"nation_id": nation_id},
        ),
        (
            "mutation($id: [Int], $position: AlliancePosition) {"
            "  editNationAlliancePosition(id: $id, alliance_position: $position) { id alliance_position }"
            "}",
            {"id": [nation_id], "position": "MEMBER"},
        ),
    ]

    for query, variables in mutations:
        try:
            data = await pw_client._query(query, variables)
            return True, f"In-game rank set via GraphQL ({list(data.keys())[0] if data else 'ok'})"
        except Exception as e:
            err = str(e)
            # Unknown field → try next mutation
            if "Cannot query field" in err or "Unknown type" in err or "Unknown argument" in err:
                continue
            # Permission / already member etc.
            if "already" in err.lower() or "member" in err.lower():
                return True, f"In-game: {err[:200]}"
            # Keep last error for form fallback message
            last_gql_err = err
            continue
    else:
        last_gql_err = "no matching GraphQL mutation"

    # 2) Form-style accept (leader session via api_key query param — works
    #    when the key is from a leader/officer with accept rights on some
    #    legacy endpoints).
    try:
        url = FORM_ACCEPT_URL.format(alliance_id=alliance_id)
        # Several historical parameter shapes
        attempts = [
            {"api_key": api_key, "acceptmember": str(nation_id)},
            {"api_key": api_key, "accept": str(nation_id)},
            {"key": api_key, "nationid": str(nation_id), "action": "accept"},
        ]
        for params in attempts:
            async with session.get(url, params=params, allow_redirects=True) as resp:
                text = (await resp.text())[:500].lower()
                if resp.status == 200 and (
                    "accepted" in text
                    or "member" in text
                    or "success" in text
                    or nation_id and str(nation_id) in text
                ):
                    return True, "In-game accept attempted via alliance form"
    except Exception as e:
        return False, f"In-game accept failed (GraphQL: {last_gql_err[:120]}; form: {e})"

    # 3) Verify by reading nation position
    try:
        nation = await pw_client.get_nation(nation_id)
        if nation:
            pos = (nation.get("alliance_position") or "").upper()
            aid = int(nation.get("alliance_id") or 0)
            if aid == int(alliance_id) and pos in ("MEMBER", "OFFICER", "HEIR", "LEADER"):
                return True, f"Nation is already {pos} in alliance"
            if aid == int(alliance_id) and pos == "APPLICANT":
                return False, (
                    "Nation is still APPLICANT in-game. "
                    "Accept them on politicsandwar.com (leader panel), then re-run if needed. "
                    f"(GraphQL: {last_gql_err[:100]})"
                )
    except Exception:
        pass

    return False, (
        "Could not change in-game rank automatically. "
        "Accept the applicant on the alliance control panel, then Discord roles/room are still applied. "
        f"({last_gql_err[:120]})"
    )
