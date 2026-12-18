"""Projects sold by units: a typology's listing follows its units, and what the bot may say about them.

The listing is what clients search and the recommender matches, so it keeps the numbers a search needs: its price is
the cheapest unit still for sale ("desde"), its area the largest one (a search for "at least 50 m²" finds it; the units
say the range), and its status follows them: available while one is, reserved when only reserved ones are left, sold
when all are. An agent's draft or withdrawn listing stays as the agent left it.

Prices are written down per unit: when the cheapest unit is sold, the "desde" goes up, and when a reservation falls
through it goes back down, and neither is a price drop. Only a unit whose own price changed is (outreach.price_drop)."""
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..models import Property, PropertyPriceHistory, PropertyStatusHistory, PropertyUnit

KEPT_BY_AGENT = ("borrador", "retirada")
DETAILED_UNITS = 20  # up to this many units for sale: each one with its payment; more: one short line each
LISTED_UNITS = 80
# A price list with one row per floor and size, and no unit numbers (Oliva): how many units of that size the floor has,
# in the row's details. How many are left is not known, so nobody is told a number (by_floor).
BY_FLOOR = "unidades por piso"
OTHER_PLAN = re.compile(r"(\d+) cuotas")  # in a unit's details: the instalments of the plans it can also be paid with


def units_of(prop: Property) -> list[PropertyUnit]:
    """Its units when they were loaded with it (every query loads them); never a database trip from sync code."""
    return [] if "units" in inspect(prop).unloaded else prop.units


def project_of(prop: Property):
    return None if "project" in inspect(prop).unloaded else prop.project


def for_sale(prop: Property) -> list[PropertyUnit]:
    return [unit for unit in units_of(prop) if unit.status == "disponible" and unit.price]


def by_floor(prop: Property) -> bool:
    """Its list gives one price per floor, not one per unit: which floors are for sale is known, how many units is not."""
    return any(BY_FLOOR in (unit.details or {}) for unit in units_of(prop))


def units_left(prop: Property) -> int | None:
    """How many units are for sale; None when it is not known (no units loaded, or a list by floor)."""
    return None if not units_of(prop) or by_floor(prop) else len(for_sale(prop))


def refresh_listing(session: AsyncSession, prop: Property, actor: str = "unidades") -> None:
    """The listing's price, area and status from its units. Nothing changes for a listing without units."""
    if not units_of(prop):
        return
    selling = for_sale(prop)
    if selling:
        cheapest = min(selling, key=lambda unit: unit.price)
        prop.price, prop.currency = cheapest.price, cheapest.currency
        areas = [unit.area_m2 for unit in selling if unit.area_m2]
        if areas:
            prop.built_area_m2 = max(areas)
    if prop.status in KEPT_BY_AGENT:
        return
    reserved = any(unit.status == "reservada" for unit in units_of(prop))
    status = "disponible" if selling else "reservada" if reserved else "vendida"
    if status != prop.status:
        session.add(PropertyStatusHistory(property_id=prop.id, from_status=prop.status, to_status=status, actor=actor,
                                          reason="según sus unidades"))
        prop.status = status


def set_price(session: AsyncSession, prop: Property, unit: PropertyUnit, price: int | None, currency: str) -> None:
    """A unit's own price; a change is written down for that unit (a real price change, not an availability one)."""
    if price is not None and unit.price is not None and (unit.price, unit.currency) != (price, currency):
        session.add(PropertyPriceHistory(property_id=prop.id, unit_code=unit.code, old_price=unit.price,
                                         new_price=price, currency=currency))
    unit.price, unit.currency = price, currency


# ---------- what clients may know ----------

def money(amount: float, currency: str) -> str:
    text = f"{round(amount):,}".replace(",", ".")
    return f"Gs. {text}" if currency == "PYG" else f"USD {text}"


def area(m2: float | None) -> str | None:
    if not m2:
        return None
    return (f"{m2:.2f}".rstrip("0").rstrip(".")).replace(".", ",") + " m²"


def span(values: list, show) -> str | None:
    values = sorted({v for v in values if v is not None})
    if not values:
        return None
    return show(values[0]) if len(values) == 1 else f"{show(values[0])} a {show(values[-1])}"


def floors(units: list[PropertyUnit]) -> str | None:
    numbers = sorted({unit.floor for unit in units if unit.floor is not None})
    if not numbers:
        return None
    return str(numbers[0]) if len(numbers) == 1 else ", ".join(map(str, numbers)) if len(numbers) <= 8 \
        else f"del {numbers[0]} al {numbers[-1]}"


def payment_text(unit: PropertyUnit) -> str | None:
    """ "entrega USD 7.956, 3 refuerzos de USD 2.652, posesión USD 5.304 y 46 cuotas de USD 692", and the other plans
    to choose from: "; o 24 de USD 1.576, 48 de USD 800, 60 de USD 661" """
    parts = []
    for part in unit.payment or []:
        amount = money(part["monto"], unit.currency)
        times = part.get("cantidad")
        parts.append(f"{times} {part['concepto']} de {amount}" if times and times > 1 else f"{part['concepto']} {amount}")
    if not parts:
        return None
    text = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " y " + parts[-1]
    others = [(int(match[1]), amount) for key, amount in (unit.details or {}).items() if (match := OTHER_PLAN.fullmatch(key))]
    if others:
        text += "; o " + ", ".join(f"{times} de {money(amount, unit.currency)}" for times, amount in sorted(others))
    return text


def unit_line(unit: PropertyUnit, with_payment: bool, named: bool = True) -> str:
    parts = [f"piso {unit.floor}" if unit.floor is not None else None, unit.orientation, area(unit.area_m2),
             money(unit.price, unit.currency)]
    text = (f"{unit.code}: " if named else "") + ", ".join(p for p in parts if p)
    if with_payment and (plan := payment_text(unit)):
        text += f" ({plan})"
    return text


def price_list_expired(prop: Property, today: date) -> bool:
    valid = project_of(prop).price_valid_until if project_of(prop) else None
    return bool(valid and today > valid)


def from_price(prop: Property) -> str | None:
    """ "desde USD 53.043" when its units for sale have different prices; None for a listing without units."""
    selling = for_sale(prop)
    if not selling or len({unit.price for unit in selling}) == 1:
        return None
    return f"desde {money(min(unit.price for unit in selling), selling[0].currency)}"


def summary(prop: Property, today: date) -> dict | None:
    """The units part of a listing's facts: how many are left, where, how big, at what prices, and each one."""
    if not units_of(prop):
        return None
    selling = sorted(for_sale(prop), key=lambda unit: (unit.price, unit.floor or 0, unit.code))
    rows = by_floor(prop)  # each one is a floor: it has no unit number to say, and is not counted as one unit
    data = {"por_piso": rows or None, "disponibles": None if rows else len(selling), "pisos": floors(selling),
            "superficies": span([unit.area_m2 for unit in selling], area),
            "precios": span([unit.price for unit in selling], lambda v: money(v, selling[0].currency)) if selling else None}
    detailed = len(selling) <= DETAILED_UNITS
    data["lista"] = [unit_line(unit, detailed, named=not rows) for unit in selling[:LISTED_UNITS]]
    if len(selling) > LISTED_UNITS:
        data["lista"].append(f"y {len(selling) - LISTED_UNITS} más")
    if price_list_expired(prop, today):
        data["aviso"] = (f"La lista de precios venció el {project_of(prop).price_valid_until:%d/%m/%Y}: un asesor confirma "
                         "los precios actuales.")
    return {key: value for key, value in data.items() if value not in (None, "", [])}


def project_facts(prop: Property) -> dict:
    """What the project shares, for a listing that belongs to one."""
    project = project_of(prop)
    if project is None:
        return {}
    data = {"proyecto": project.name, "desarrolladora": project.developer, "tipologia": prop.typology,
            "plan_de_pago": project.payment_plan or [], "condiciones": project.conditions or [],
            "aparte": project.extras or [], "obra": project.construction}
    if project.price_list:
        valid = f", vigente hasta el {project.price_valid_until:%d/%m/%Y}" if project.price_valid_until else ""
        data["lista_de_precios"] = project.price_list + valid
    return {key: value for key, value in data.items() if value not in (None, "", [])}


def today(now: datetime | None = None) -> date:
    """The agency's date (a price list valid "hasta el 31/10" is valid all that day there)."""
    zone = ZoneInfo(settings.tenant_timezone)
    return (now.astimezone(zone) if now else datetime.now(zone)).date()
