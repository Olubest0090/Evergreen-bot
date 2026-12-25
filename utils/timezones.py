"""
Country / city list for /timezone, plus reading many members' timezones.

Built from the tzdata files zone.tab and iso3166.tab. Inside one country,
cities that keep the same time all year appear only once.
"""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from utils import database

# extra words people type -> country code
ALIASES = {"usa": "US", "us": "US", "america": "US", "uk": "GB", "england": "GB", "uae": "AE"}


def _read(name: str) -> str:
    try:
        from importlib import resources
        return resources.files("tzdata").joinpath("zoneinfo", name).read_text(encoding="utf-8")
    except (ModuleNotFoundError, FileNotFoundError):
        return Path("/usr/share/zoneinfo", name).read_text(encoding="utf-8")


def _rows(name: str):
    for line in _read(name).splitlines():
        if line and not line.startswith("#"):
            yield line.split("\t")


@lru_cache(maxsize=1)
def entries() -> list[tuple[str, str, str]]:
    """(country code, label, IANA zone)."""
    countries = {r[0]: r[1] for r in _rows("iso3166.tab")}
    year = datetime.now().year
    seen, out = set(), []
    for row in _rows("zone.tab"):
        code, zone = row[0], row[2]
        z = ZoneInfo(zone)
        key = (code,) + tuple(datetime(year, month, 15, 12, tzinfo=z).utcoffset() for month in (1, 4, 7, 10))
        if key in seen:
            continue
        seen.add(key)
        city = zone.split("/")[-1].replace("_", " ")
        out.append((code, f"{countries.get(code, code)}: {city}"[:100], zone))
    out.sort(key=lambda e: e[1])
    return out


def search(text: str, limit: int = 25) -> list[tuple[str, str]]:
    """(label, zone) pairs matching a country or city; best matches first."""
    q = (text or "").strip().lower()
    alias = ALIASES.get(q)
    ranked = []
    for code, label, zone in entries():
        low = label.lower()
        country, _, city = low.partition(": ")
        if alias:
            rank = 0 if code == alias else None
        elif country.startswith(q) or city.startswith(q):
            rank = 0
        elif q in low:
            rank = 1
        else:
            rank = None
        if rank is not None:
            ranked.append((rank, label, zone))
    ranked.sort()
    return [(label, zone) for _, label, zone in ranked[:limit]]


async def list_for_users(user_ids: list[int]) -> dict[int, str]:
    """{user_id: stored timezone} from ai_user_timezones, 100 ids per request."""
    result: dict[int, str] = {}
    url = database._base_url + "/rest/v1/ai_user_timezones"
    for start in range(0, len(user_ids), 100):
        ids = ",".join(str(int(i)) for i in user_ids[start:start + 100])
        params = {"user_id": f"in.({ids})", "select": "user_id,tz"}
        async with database._session.get(url, params=params) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Supabase error {resp.status}: {(await resp.text())[:300]}")
            for row in await resp.json():
                result[int(row["user_id"])] = row["tz"]
    return result
