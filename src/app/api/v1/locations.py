"""Admin panel endpoints for placing a property on the map."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...models import Property, Tenant
from ...services.google_maps import GoogleMapsClient
from ...services.public_location import refresh_public_location
from ..deps import api_error, current_tenant, get_maps, get_session, require_panel_key

router = APIRouter(prefix="/api/v1/admin", dependencies=[Depends(require_panel_key)], tags=["admin: locations"])


class LocationUpdate(BaseModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    source: Literal["pin", "geocoded"] = "pin"
    version: int = Field(ge=1)


@router.get("/geocode")
async def geocode(q: str = Query(min_length=3, max_length=300), maps: GoogleMapsClient = Depends(get_maps)):
    """Address -> candidate points, used to center the panel map before the agent drops the exact pin."""
    matches = await maps.geocode_address(q)
    return [{"formatted_address": m.formatted_address, "latitude": m.latitude, "longitude": m.longitude,
             "precision": m.precision, "place_id": m.place_id} for m in matches]


@router.put("/properties/{property_id}/location")
async def set_location(property_id: UUID, payload: LocationUpdate, tenant: Tenant = Depends(current_tenant),
                       session: AsyncSession = Depends(get_session)):
    prop = await session.scalar(select(Property).where(Property.id == property_id, Property.tenant_id == tenant.id))
    if prop is None:
        raise api_error(404, "property_not_found", "Propiedad no encontrada")
    if prop.version != payload.version:
        raise api_error(409, "version_conflict", "La propiedad fue modificada por otra persona", current_version=prop.version)
    prop.latitude, prop.longitude, prop.location_source = payload.latitude, payload.longitude, payload.source
    refresh_public_location(prop)
    prop.version += 1
    await session.commit()
    return {"id": str(prop.id), "latitude": prop.latitude, "longitude": prop.longitude,
            "location_source": prop.location_source, "version": prop.version}
