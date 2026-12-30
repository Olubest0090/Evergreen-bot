"""
Read-only lookups for /mydeposit and /mystockpile.

The econ_ tables belong to the econ website. Nothing here writes to them.
"""
from utils import database

RESOURCES = (
    "money", "food", "coal", "oil", "uranium", "iron", "bauxite",
    "lead", "gasoline", "munitions", "steel", "aluminum",
)


async def _select(table: str, **params) -> list:
    url = f"{database._base_url}/rest/v1/{table}"
    async with database._session.get(url, params=params) as resp:
        if resp.status != 200:
            raise RuntimeError(f"{table} read failed {resp.status}: {await resp.text()}")
        return await resp.json()


async def get_member(discord_id: int) -> dict | None:
    """The website account for this Discord user (only if active)."""
    rows = await _select(
        "econ_members",
        discord_id=f"eq.{discord_id}",
        status="eq.active",
        select="id,nation_id,leader_name,nation_name,alliance_id,prot_gov,prot_leader",
    )
    return rows[0] if rows else None


async def get_setting(key: str) -> dict:
    rows = await _select("econ_settings", key=f"eq.{key}", select="value")
    return (rows[0].get("value") or {}) if rows else {}


async def get_staff_row(discord_id: int) -> dict | None:
    rows = await _select("econ_staff", discord_id=f"eq.{discord_id}", select="role,perms")
    return rows[0] if rows else None


async def is_prot(alliance_id: int) -> bool:
    return bool(await _select("econ_prots", alliance_id=f"eq.{alliance_id}", select="alliance_id"))


async def get_balances(member_id: str) -> dict:
    rows = await _select("econ_balances", member_id=f"eq.{member_id}", select="resource,balance")
    return {r["resource"]: float(r["balance"] or 0) for r in rows}


async def get_stockpile(pw_client, nation_id: int) -> dict | None:
    """Live resources. Returns None if the API key is not allowed to see them."""
    query = """
    query($id: [Int]) {
      nations(id: $id, first: 1) {
        data { %s }
      }
    }
    """ % " ".join(RESOURCES)
    data = await pw_client._query(query, {"id": [int(nation_id)]})
    rows = data["nations"]["data"]
    if not rows or all(rows[0].get(r) is None for r in RESOURCES):
        return None
    return {r: float(rows[0].get(r) or 0) for r in RESOURCES}
