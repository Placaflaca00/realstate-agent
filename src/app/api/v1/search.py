from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ...ai.schemas import SearchFilters
from ...models import Tenant
from ...services.google_maps import GoogleMapsClient
from ...services.property_search import resolve_places, search_properties
from ..deps import current_tenant, get_maps, get_session, require_panel_key

# Panel-only until Redis rate limiting exists: every call with `near` spends a Google Places request.
router = APIRouter(prefix="/api/v1/properties", dependencies=[Depends(require_panel_key)], tags=["search"])


class SearchRequest(BaseModel):
    filters: SearchFilters = Field(default_factory=SearchFilters)
    lead_id: UUID | None = None
    limit: int = Field(default=10, ge=1, le=50)


@router.post("/search")
async def search(payload: SearchRequest, tenant: Tenant = Depends(current_tenant),
                 session: AsyncSession = Depends(get_session), maps: GoogleMapsClient = Depends(get_maps)):
    resolved, unresolved = await resolve_places(maps, payload.filters.near) if payload.filters.near else ([], [])
    if unresolved:
        # Searching without a place the client asked for would return misleading results.
        return {"places": [], "unresolved": [{"name": u.request.name, "kind": u.request.kind, "reason": u.reason}
                                             for u in unresolved], "results": []}
    page = await search_properties(session, tenant.id, payload.filters, resolved, payload.lead_id, payload.limit)
    return {
        "places": [{"query": p.request.name, "name": p.match.name, "formatted_address": p.match.formatted_address,
                    "latitude": p.match.latitude, "longitude": p.match.longitude, "measured_as": "area" if p.is_area else "point",
                    "max_distance_m": p.request.max_distance_m} for p in resolved],
        "unresolved": [],
        "total": page.total,
        "results": [{
            "id": str(m.property.id), "reference_code": m.property.reference_code, "title": m.property.title,
            "operation": m.property.operation, "property_type": m.property.property_type, "price": m.property.price,
            "currency": m.property.currency, "bedrooms": m.property.bedrooms, "city": m.property.city,
            "neighborhood": m.property.neighborhood, "latitude": m.property.latitude, "longitude": m.property.longitude,
            "distances_m": m.distances_m,
        } for m in page.matches],
    }
