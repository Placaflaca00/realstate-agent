"""Public listing API for the website. Never returns exact coordinates; the address only when the agency allows it."""
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.config import settings
from ...models import Property, PropertyMedia, Tenant
from ..deps import api_error, current_tenant, get_session

router = APIRouter(prefix="/api/v1/public", tags=["public"])

def telegram_link(code: str) -> str:
    return f"https://t.me/{settings.telegram_bot_username}?start=web-{quote(code)}"  # the bot knows it came from here


def listing(prop: Property, media: list[str]) -> dict:
    data = {
        "code": prop.reference_code, "title": prop.title, "operation": prop.operation, "type": prop.property_type,
        "stage": prop.stage, "delivery_date": prop.delivery_date.isoformat() if prop.delivery_date else None,
        "price": prop.price, "currency": prop.currency, "bedrooms": prop.bedrooms, "bathrooms": prop.bathrooms,
        "built_area_m2": prop.built_area_m2, "land_area_m2": prop.land_area_m2, "city": prop.city,
        "neighborhood": prop.neighborhood, "location_reference": prop.location_reference, "amenities": prop.amenities,
        "photos": media, "telegram_url": telegram_link(prop.reference_code),
        "approximate_location": None,
    }
    if prop.public_latitude is not None and prop.public_longitude is not None:
        data["approximate_location"] = {"latitude": prop.public_latitude, "longitude": prop.public_longitude,
                                        "radius_m": prop.public_radius_m}
    return data


async def media_urls(session: AsyncSession, property_ids: list) -> dict:
    rows = await session.execute(select(PropertyMedia.property_id, PropertyMedia.url)
                                 .where(PropertyMedia.property_id.in_(property_ids), PropertyMedia.kind == "photo")
                                 .order_by(PropertyMedia.is_cover.desc(), PropertyMedia.sort_order))
    grouped: dict = {}
    for property_id, url in rows:
        grouped.setdefault(property_id, []).append(url)
    return grouped


@router.get("/site")
async def site():
    return {"agency_name": settings.agency_name, "telegram_bot_username": settings.telegram_bot_username,
            "telegram_url": f"https://t.me/{settings.telegram_bot_username}?start=web"}


@router.get("/listings")
async def listings(operation: Literal["venta", "alquiler", "alquiler_temporal"] | None = None,
                   tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    stmt = select(Property).where(Property.tenant_id == tenant.id, Property.status == "disponible")
    if operation:
        stmt = stmt.where(Property.operation == operation)
    props = list(await session.scalars(stmt.order_by(Property.published_at.desc().nulls_last(), Property.reference_code)))
    media = await media_urls(session, [p.id for p in props])
    return [listing(p, media.get(p.id, [])) for p in props]


@router.get("/listings/{code}")
async def listing_detail(code: str, tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    prop = await session.scalar(select(Property).where(Property.tenant_id == tenant.id, Property.status == "disponible",
                                                       func.upper(Property.reference_code) == code.upper()))
    if prop is None:
        raise api_error(404, "listing_not_found", "Propiedad no encontrada")
    data = listing(prop, (await media_urls(session, [prop.id])).get(prop.id, []))
    data["description"] = prop.description or ""
    data["monthly_expenses"] = prop.monthly_expenses
    if prop.show_exact_address and prop.address:
        data["address"] = prop.address
    return data
