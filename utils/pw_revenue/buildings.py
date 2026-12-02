"""City improvements: costs, upkeep, pollution, caps, commerce and per-turn profit.

Port of link.locutus.discord.apiv1.enums.city.building.Buildings and the classes in
.../building/imp (ABuilding, AResourceBuilding, APowerBuilding, ACommerceBuilding,
FarmBuilding, BuildingBuilder) from Locutus (AGPL-3.0, Copyright (c) xdnw and
contributors, https://github.com/xdnw/locutus). Translated from Java to Python for
the Evergreen MILCOM bot; numbers and behaviour are kept identical. See NOTICE and LICENSE.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from utils.pw_revenue import resources as R
from utils.pw_revenue.resources import HasProject

# kinds (Locutus BuildingType)
POWER, RAW, MANUFACTURING, COMMERCE, SERVICE, MILITARY = "POWER", "RAW", "MANUFACTURING", "COMMERCE", "SERVICE", "MILITARY"


@dataclass(frozen=True)
class Building:
    name: str                      # Locutus building name, e.g. "impCoalpower"
    api_field: str                 # field name on the P&W API v3 City object, e.g. "coalpower"
    kind: str
    pollution_base: int = 0
    cap_base: int = 10 ** 9        # Integer.MAX_VALUE in Locutus (uncapped)
    money_upkeep: float = 0
    commerce: int = 0              # ACommerceBuilding.getCommerce
    resource: Optional[int] = None  # output resource index (resource buildings and farms)
    power_resource: Optional[int] = None   # APowerBuilding: fuel consumed (None = wind)
    power_input_amt: float = 0
    power_infra_levels: int = 0    # infra per unit of fuel (infraLevels / "getInfraBase")
    power_infra_max: int = 0       # infra one plant can power ("getInfraMax")

    # ------------------------------------------------------------ per-project variants
    def pollution(self, has_project: HasProject) -> int:
        base = self.pollution_base
        n = self.api_field
        if n == "farm":
            return base // 2 if has_project("GREEN_TECHNOLOGIES") else base
        if n in ("gasrefinery", "steelmill", "aluminumrefinery", "munitionsfactory"):
            return (base * 3) // 4 if has_project("GREEN_TECHNOLOGIES") else base   # Java int division
        if n == "subway":
            return base + (-25 if has_project("GREEN_TECHNOLOGIES") else 0)
        if n == "recyclingcenter":
            return base - 5 if has_project("RECYCLING_INITIATIVE") else base
        return base

    def cap(self, has_project: HasProject) -> int:
        val = self.cap_base
        n = self.api_field
        if n == "mall":
            if has_project("TELECOMMUNICATIONS_SATELLITE"):
                val += 1
        elif n == "bank":
            if has_project("INTERNATIONAL_TRADE_CENTER"):
                val += 1
        elif n == "hospital":
            if has_project("CLINICAL_RESEARCH_CENTER"):
                val += 1
        elif n == "recyclingcenter":
            if has_project("RECYCLING_INITIATIVE"):
                val += 1
        return val

    def upkeep(self, resource_index: int, has_project: HasProject) -> float:
        """Upkeep of one building in `resource_index` per 12 turns. Only money upkeep exists."""
        base = self.money_upkeep if resource_index == R.MONEY else 0.0
        if self.kind in (RAW, MANUFACTURING) and has_project("GREEN_TECHNOLOGIES"):
            return base * 0.9
        return base

    @property
    def is_resource_building(self) -> bool:
        return self.kind in (RAW, MANUFACTURING)

    # ------------------------------------------------------------ profit (ABuilding / AResourceBuilding)
    def profit(self, continent, rads: float, date: int, has_project: HasProject, land: float,
               buffer: list, turns: int, amt: int, produced: Optional[list] = None) -> list:
        """Add this building's per-`turns` upkeep and production to `buffer`
        (ABuilding.profit + AResourceBuilding.profit). If `produced` is given, the gross
        output of resource buildings is also added to it (used to show production and
        consumption separately)."""
        if amt > 0:
            for t in range(R.NUM_RESOURCES):
                buffer[t] -= self.upkeep(t, has_project) * amt * turns / 12
        if self.is_resource_building:
            spec = R.SPECS[self.resource]
            production = spec.production(continent, rads, has_project, land, amt, date)
            if production != 0:
                buffer[spec.index] += production * turns / 12
                if produced is not None:
                    produced[spec.index] += production * turns / 12
                input_amt = spec.input_amount(continent, rads, has_project, land, amt)
                for input_index in spec.inputs:
                    if input_amt != 0:
                        buffer[input_index] -= input_amt * turns / 12
        return buffer

    # ------------------------------------------------------------ power (APowerBuilding)
    def power_resource_consumed(self, infra: int) -> float:
        """Units of fuel purchased for `infra` infrastructure on this plant (Java int division)."""
        if self.power_resource is not None:
            return (min(infra, self.power_infra_max) + self.power_infra_levels - 1) // self.power_infra_levels
        return 0

    def power_consumption(self, infra: int, buffer: list, turns: int) -> list:
        if self.power_resource is not None:
            amt = self.power_resource_consumed(infra)
            buffer[self.power_resource] -= amt * self.power_input_amt * turns / 12
        return buffer


def _b(name, api_field, kind, **kw) -> Building:
    return Building(name=name, api_field=api_field, kind=kind, **kw)


COAL_POWER = _b("impCoalpower", "coalpower", POWER, pollution_base=8, money_upkeep=1200,
                power_resource=R.COAL, power_input_amt=1.2, power_infra_levels=100, power_infra_max=500)
OIL_POWER = _b("impOilpower", "oilpower", POWER, pollution_base=6, money_upkeep=1800,
               power_resource=R.OIL, power_input_amt=1.2, power_infra_levels=100, power_infra_max=500)
NUCLEAR_POWER = _b("impNuclearpower", "nuclearpower", POWER, money_upkeep=10500,
                   power_resource=R.URANIUM, power_input_amt=3.125, power_infra_levels=1000, power_infra_max=2000)
WIND_POWER = _b("impWindpower", "windpower", POWER, money_upkeep=500,
                power_resource=None, power_input_amt=0, power_infra_levels=250, power_infra_max=250)

COAL_MINE = _b("impCoalmine", "coalmine", RAW, pollution_base=12, money_upkeep=400, cap_base=10, resource=R.COAL)
OIL_WELL = _b("impOilwell", "oilwell", RAW, pollution_base=12, money_upkeep=600, cap_base=10, resource=R.OIL)
BAUXITE_MINE = _b("impBauxitemine", "bauxitemine", RAW, pollution_base=12, money_upkeep=1600, cap_base=10, resource=R.BAUXITE)
IRON_MINE = _b("impIronmine", "ironmine", RAW, pollution_base=12, money_upkeep=1600, cap_base=10, resource=R.IRON)
LEAD_MINE = _b("impLeadmine", "leadmine", RAW, pollution_base=12, money_upkeep=1500, cap_base=10, resource=R.LEAD)
URANIUM_MINE = _b("impUramine", "uramine", RAW, pollution_base=20, money_upkeep=5000, cap_base=5, resource=R.URANIUM)
FARM = _b("impFarm", "farm", RAW, pollution_base=2, money_upkeep=300, cap_base=20, resource=R.FOOD)

GAS_REFINERY = _b("impGasrefinery", "gasrefinery", MANUFACTURING, pollution_base=32, money_upkeep=4000, cap_base=5, resource=R.GASOLINE)
STEEL_MILL = _b("impSteelmill", "steelmill", MANUFACTURING, pollution_base=40, money_upkeep=4000, cap_base=5, resource=R.STEEL)
ALUMINUM_REFINERY = _b("impAluminumrefinery", "aluminumrefinery", MANUFACTURING, pollution_base=40, money_upkeep=2500, cap_base=5, resource=R.ALUMINUM)
MUNITIONS_FACTORY = _b("impMunitionsfactory", "munitionsfactory", MANUFACTURING, pollution_base=32, money_upkeep=3500, cap_base=5, resource=R.MUNITIONS)

SUBWAY = _b("impSubway", "subway", COMMERCE, pollution_base=-45, money_upkeep=3250, cap_base=1, commerce=8)
MALL = _b("impMall", "mall", COMMERCE, pollution_base=2, money_upkeep=5400, cap_base=4, commerce=8)
STADIUM = _b("impStadium", "stadium", COMMERCE, pollution_base=5, money_upkeep=12150, cap_base=3, commerce=10)
BANK = _b("impBank", "bank", COMMERCE, money_upkeep=1800, cap_base=5, commerce=6)
SUPERMARKET = _b("impSupermarket", "supermarket", COMMERCE, money_upkeep=600, cap_base=4, commerce=4)

POLICE_STATION = _b("impPolicestation", "policestation", SERVICE, pollution_base=1, money_upkeep=750, cap_base=5)
HOSPITAL = _b("impHospital", "hospital", SERVICE, pollution_base=4, money_upkeep=1000, cap_base=5)
RECYCLING_CENTER = _b("impRecyclingcenter", "recyclingcenter", SERVICE, pollution_base=-70, money_upkeep=2500, cap_base=3)

BARRACKS = _b("impBarracks", "barracks", MILITARY, cap_base=5)
FACTORY = _b("impFactory", "factory", MILITARY, cap_base=5)
HANGAR = _b("impHangars", "hangar", MILITARY, cap_base=5)
DRYDOCK = _b("impDrydock", "drydock", MILITARY, cap_base=3)

# Declaration order from Locutus Buildings.java
BUILDINGS = (
    COAL_POWER, OIL_POWER, NUCLEAR_POWER, WIND_POWER,
    COAL_MINE, OIL_WELL, BAUXITE_MINE, IRON_MINE, LEAD_MINE, URANIUM_MINE, FARM,
    GAS_REFINERY, STEEL_MILL, ALUMINUM_REFINERY, MUNITIONS_FACTORY,
    SUBWAY, MALL, STADIUM, BANK, SUPERMARKET,
    POLICE_STATION, HOSPITAL, RECYCLING_CENTER,
    BARRACKS, FACTORY, HANGAR, DRYDOCK,
)
BY_API_FIELD = {b.api_field: b for b in BUILDINGS}
POWER_BUILDINGS = tuple(b for b in BUILDINGS if b.kind == POWER)
COMMERCE_BUILDINGS = (SUBWAY, MALL, STADIUM, BANK, SUPERMARKET)
RESOURCE_BUILDING_BY_RESOURCE = {b.resource: b for b in BUILDINGS if b.is_resource_building}
