"""Admin panel: agents create listings, upload photos and change their status. The bot reads the same tables,
so a listing marked sold stops being offered right away (searches only return status "disponible")."""
import mimetypes
import re
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from ...models import (
    Agent,
    Handoff,
    Lead,
    LeadNote,
    LeadProfile,
    LeadSignal,
    LearnedAnswer,
    Match,
    Offer,
    OfferDocument,
    Opportunity,
    Project,
    Property,
    PropertyMedia,
    PropertyPriceHistory,
    PropertyStatusHistory,
    PropertyUnit,
    SellerOffer,
    Tenant,
    Visit,
)
from ...models.leads import NOTE_CATEGORIES, NOTE_TOPICS, OUTREACH_MODES, SELLER_OFFER_STATUSES
from ...models.properties import CURRENCIES, OPERATIONS, PROPERTY_STATUSES, PROPERTY_TYPES, STAGES, UNIT_STATUSES
from ...services import knowledge, metrics, outreach, photo_sets, project_update, quality, ranker, seller_offers
from ...services.documents import stored_file
from ...services.google_maps import GoogleMapsClient
from ...services.learning import label_match
from ...services.photos import local_file, save_uploaded_photo
from ...services.project_checklist import apply_answer, missing
from ...services.project_draft import drafts_folder, include
from ...services.project_import import building_code
from ...services.public_location import refresh_public_location
from ...services.taste_profile import active_notes, agent_note, agent_remove, behaviour
from ...services.units import KEPT_BY_AGENT, for_sale, project_of, refresh_listing, set_price, units_of
from ..deps import api_error, current_tenant, get_session, require_panel_key

router = APIRouter(prefix="/api/v1/admin", dependencies=[Depends(require_panel_key)], tags=["admin: panel"])

CODE_PREFIX = "PROP-"
CLOSED_STATUSES = {"vendida", "alquilada"}
MAX_PHOTOS_PER_UPLOAD = 30


class PropertyIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str = Field(default="", max_length=5000)
    operation: Literal[OPERATIONS]
    property_type: Literal[PROPERTY_TYPES]
    price: int = Field(ge=0)
    currency: Literal[CURRENCIES] = "USD"
    stage: Literal[STAGES] = "terminada"  # "en_pozo": not built yet, offered only to investors
    delivery_date: date | None = None     # en pozo: the month it is handed over (the panel sends day 1)
    bedrooms: int | None = Field(default=None, ge=0, le=100)
    bathrooms: int | None = Field(default=None, ge=0, le=100)
    built_area_m2: float | None = Field(default=None, ge=0)
    land_area_m2: float | None = Field(default=None, ge=0)
    amenities: list[str] = Field(default_factory=list, max_length=40)
    city: str = Field(min_length=2, max_length=120)
    neighborhood: str | None = Field(default=None, max_length=120)
    address: str | None = Field(default=None, max_length=300)
    show_exact_address: bool = False
    location_reference: str | None = Field(default=None, max_length=300)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    project_id: UUID | None = None  # a typology of a project (its units are edited apart)
    typology: str | None = Field(default=None, max_length=80)
    publish: bool = True  # False keeps it as "borrador" (hidden from the website and the bot)

    @model_validator(mode="after")
    def coordinates_pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude y longitude van juntas")
        if self.stage == "en_pozo" and self.operation != "venta":
            raise ValueError("Una propiedad en pozo todavía no se puede alquilar: elegí la operación Venta.")
        if self.stage == "terminada":
            self.delivery_date = None
        self.amenities = [a.strip().lower() for a in self.amenities if a.strip()]
        return self


class PropertyUpdate(PropertyIn):
    version: int = Field(ge=1)
    publish: bool = False  # editing never changes the status; the status buttons do


class StatusChange(BaseModel):
    status: Literal[PROPERTY_STATUSES]
    version: int = Field(ge=1)
    buyer_lead_id: UUID | None = None
    reason: str | None = Field(default=None, max_length=300)


def summary(prop: Property, cover: str | None, buyer: Lead | None = None, photos_reviewed: bool | None = None) -> dict:
    return {
        "id": str(prop.id), "code": prop.reference_code, "title": prop.title, "status": prop.status,
        "project": project_of(prop).name if project_of(prop) else None, "typology": prop.typology,
        "units_available": len(for_sale(prop)) if units_of(prop) else None, "units_total": len(units_of(prop)) or None,
        "operation": prop.operation, "type": prop.property_type, "price": prop.price, "currency": prop.currency,
        "stage": prop.stage, "delivery_date": prop.delivery_date.isoformat() if prop.delivery_date else None,
        "city": prop.city, "neighborhood": prop.neighborhood, "cover": cover, "version": prop.version,
        "has_location": prop.latitude is not None,
        "buyer": {"id": str(buyer.id), "name": buyer.name, "phone": buyer.phone} if buyer else None,
        "closed_at": prop.closed_at, "photos_reviewed": photos_reviewed,
    }


async def get_property(session: AsyncSession, tenant: Tenant, property_id: UUID) -> Property:
    prop = await session.scalar(select(Property).where(Property.id == property_id, Property.tenant_id == tenant.id))
    if prop is None:
        raise api_error(404, "property_not_found", "Propiedad no encontrada")
    return prop


def check_version(prop: Property, version: int) -> None:
    if prop.version != version:
        raise api_error(409, "version_conflict", "La propiedad fue modificada por otra persona. Recargá la página.",
                        current_version=prop.version)


async def next_code(session: AsyncSession, tenant: Tenant) -> str:
    codes = await session.scalars(select(Property.reference_code).where(Property.tenant_id == tenant.id,
                                                                        Property.reference_code.startswith(CODE_PREFIX)))
    numbers = [int(m.group(1)) for code in codes if (m := re.fullmatch(rf"{CODE_PREFIX}(\d+)", code))]
    return f"{CODE_PREFIX}{max(numbers, default=0) + 1:03d}"


def apply_fields(prop: Property, data: PropertyIn) -> None:
    location_changed = (prop.latitude, prop.longitude) != (data.latitude, data.longitude)
    for field in ("title", "description", "operation", "property_type", "price", "currency", "stage", "delivery_date",
                  "bedrooms", "bathrooms",
                  "built_area_m2", "land_area_m2", "amenities", "city", "neighborhood", "address",
                  "show_exact_address", "location_reference", "latitude", "longitude", "project_id", "typology"):
        setattr(prop, field, getattr(data, field))
    if location_changed:
        prop.location_source = "pin" if data.latitude is not None else None
        refresh_public_location(prop)


def full(prop: Property, photos: list[PropertyMedia], buyer: Lead | None) -> dict:
    data = summary(prop, next((m.url for m in photo_sets.own_photos(photos)), None), buyer)
    data.update({
        "property_type": prop.property_type, "description": prop.description, "bedrooms": prop.bedrooms, "bathrooms": prop.bathrooms,
        "built_area_m2": prop.built_area_m2, "land_area_m2": prop.land_area_m2, "amenities": prop.amenities,
        "address": prop.address, "show_exact_address": prop.show_exact_address,
        "location_reference": prop.location_reference, "latitude": prop.latitude, "longitude": prop.longitude,
        "photos": [photo_json(m) for m in photos],
        "project_id": str(prop.project_id) if prop.project_id else None,
        "units": [unit_json(unit) for unit in units_of(prop)],
    })
    return data


def unit_json(unit: PropertyUnit) -> dict:
    return {"id": str(unit.id), "code": unit.code, "floor": unit.floor, "area_m2": unit.area_m2,
            "terrace_m2": unit.terrace_m2, "total_m2": unit.total_m2, "orientation": unit.orientation,
            "price": unit.price, "currency": unit.currency, "status": unit.status, "payment": unit.payment or [],
            "details": unit.details or {}}


@router.get("/properties")
async def list_properties(status: str | None = None, q: str | None = None, tenant: Tenant = Depends(current_tenant),
                          session: AsyncSession = Depends(get_session)):
    stmt = select(Property, Lead).outerjoin(Lead, Lead.id == Property.buyer_lead_id).where(Property.tenant_id == tenant.id)
    if status:
        stmt = stmt.where(Property.status == status)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(Property.title.ilike(pattern), Property.reference_code.ilike(pattern),
                              Property.city.ilike(pattern), Property.typology.ilike(pattern),
                              Property.project_id.in_(select(Project.id).where(Project.tenant_id == tenant.id,
                                                                               Project.name.ilike(pattern)))))
    rows = list(await session.execute(stmt.order_by(Property.updated_at.desc())))
    photos = await photo_sets.listing_photos(session, [p.id for p, _ in rows], hidden=True)
    shown = {pid: photo_sets.own_photos([m for m in of_it if not m.hidden]) for pid, of_it in photos.items()}
    return [summary(prop, next((m.url for m in shown.get(prop.id, [])), None), buyer,
                    photo_sets.reviewed(reviewed_at(prop), photos[prop.id]) if photos.get(prop.id) else None)
            for prop, buyer in rows]


def reviewed_at(prop: Property) -> datetime | None:
    """When the advisor last checked this listing's photos: its building's for a typology."""
    project = project_of(prop)
    return project.photos_reviewed_at if project else prop.photos_reviewed_at


async def shown_photos(session: AsyncSession, prop: Property) -> list[PropertyMedia]:
    """What clients see of this listing: its building's photos too, without the hidden ones."""
    return (await photo_sets.listing_photos(session, [prop.id])).get(prop.id, [])


@router.get("/properties/{property_id}")
async def property_detail(property_id: UUID, tenant: Tenant = Depends(current_tenant),
                          session: AsyncSession = Depends(get_session)):
    prop = await get_property(session, tenant, property_id)
    buyer = await session.get(Lead, prop.buyer_lead_id) if prop.buyer_lead_id else None
    return full(prop, await shown_photos(session, prop), buyer)


async def check_project(session: AsyncSession, tenant: Tenant, project_id: UUID | None) -> None:
    if project_id and await session.scalar(select(Project.id).where(Project.id == project_id,
                                                                    Project.tenant_id == tenant.id)) is None:
        raise api_error(404, "project_not_found", "Proyecto no encontrado")


@router.post("/properties", status_code=201)
async def create_property(payload: PropertyIn, tenant: Tenant = Depends(current_tenant),
                          session: AsyncSession = Depends(get_session)):
    await check_project(session, tenant, payload.project_id)
    code = await next_code(session, tenant)
    agent_id = await session.scalar(select(Agent.id).where(Agent.tenant_id == tenant.id, Agent.is_active)
                                    .order_by(Agent.created_at).limit(1))
    prop = Property(tenant_id=tenant.id, reference_code=code, slug=code.lower(), listing_agent_id=agent_id,
                    status="disponible" if payload.publish else "borrador", version=1)
    apply_fields(prop, payload)
    if payload.publish:
        prop.published_at = datetime.now(UTC)
    session.add(prop)
    await session.flush()
    session.add(PropertyStatusHistory(property_id=prop.id, from_status=None, to_status=prop.status, actor="panel"))
    await session.commit()
    await session.refresh(prop, ["project", "units"])
    return full(prop, [], None)


@router.put("/properties/{property_id}")
async def update_property(property_id: UUID, payload: PropertyUpdate, tenant: Tenant = Depends(current_tenant),
                          session: AsyncSession = Depends(get_session)):
    prop = await get_property(session, tenant, property_id)
    check_version(prop, payload.version)
    await check_project(session, tenant, payload.project_id)
    if prop.units:  # price and area come from the units ("desde"): edited unit by unit
        payload.price, payload.currency, payload.built_area_m2 = prop.price, prop.currency, prop.built_area_m2
    if (prop.price, prop.currency) != (payload.price, payload.currency):
        session.add(PropertyPriceHistory(property_id=prop.id, old_price=prop.price, new_price=payload.price,
                                         currency=payload.currency))
    apply_fields(prop, payload)
    prop.version += 1
    await session.commit()
    buyer = await session.get(Lead, prop.buyer_lead_id) if prop.buyer_lead_id else None
    return full(prop, await shown_photos(session, prop), buyer)


@router.post("/properties/{property_id}/status")
async def change_status(property_id: UUID, payload: StatusChange, tenant: Tenant = Depends(current_tenant),
                        session: AsyncSession = Depends(get_session)):
    prop = await get_property(session, tenant, property_id)
    check_version(prop, payload.version)
    if prop.units and payload.status not in ("disponible", *KEPT_BY_AGENT):
        raise api_error(409, "status_from_units", "El estado de esta tipología sale de sus unidades: marcá cada unidad "
                                                  "como reservada o vendida.")
    buyer = None
    if payload.status in CLOSED_STATUSES:
        if payload.buyer_lead_id:
            buyer = await session.scalar(select(Lead).where(Lead.id == payload.buyer_lead_id, Lead.tenant_id == tenant.id))
            if buyer is None:
                raise api_error(404, "lead_not_found", "Cliente no encontrado")
            buyer.stage = "ganado"
        prop.buyer_lead_id = buyer.id if buyer else None
        prop.closed_at = datetime.now(UTC)
    else:
        prop.buyer_lead_id, prop.closed_at = None, None
    if payload.status == "disponible" and prop.published_at is None:
        prop.published_at = datetime.now(UTC)
    session.add(PropertyStatusHistory(property_id=prop.id, from_status=prop.status, to_status=payload.status,
                                      actor="panel", reason=payload.reason))
    prop.status = payload.status
    refresh_listing(session, prop, actor="panel")  # published again: available only while a unit is
    prop.version += 1
    await session.commit()
    return full(prop, await shown_photos(session, prop), buyer)


@router.delete("/properties/{property_id}", status_code=204)
async def delete_property(property_id: UUID, version: int, tenant: Tenant = Depends(current_tenant),
                          session: AsyncSession = Depends(get_session)):
    """Only for listings loaded by mistake. One with visits or client conversations is archived instead
    (status "retirada"), so that history is kept."""
    prop = await get_property(session, tenant, property_id)
    check_version(prop, version)
    used = await session.scalar(select(or_(exists().where(Visit.property_id == prop.id),
                                           exists().where(Handoff.property_id == prop.id),
                                           exists().where(Offer.property_id == prop.id))))
    if used:
        raise api_error(409, "property_in_use", "Tiene visitas o consultas de clientes: retirala en vez de borrarla.")
    files = [local_file(m.url) for m in await photos_of(session, prop.id)]
    await session.delete(prop)
    await session.commit()
    for path in files:
        if path:
            path.unlink(missing_ok=True)


# ---------- Projects sold by units (official listings, 28/10/2026) ----------

class ProjectIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    developer: str | None = Field(default=None, max_length=160)
    description: str = Field(default="", max_length=5000)
    payment_plan: list[str] = Field(default_factory=list, max_length=20)  # one line each: "15% de entrega"
    conditions: list[str] = Field(default_factory=list, max_length=20)
    extras: list[str] = Field(default_factory=list, max_length=20)        # "Cocheras del 1.er nivel: USD 16.000"
    price_list: str | None = Field(default=None, max_length=200)
    price_valid_until: date | None = None
    construction: str | None = Field(default=None, max_length=300)
    agent_notes: str = Field(default="", max_length=5000)

    @model_validator(mode="after")
    def clean(self):
        for field in ("payment_plan", "conditions", "extras"):
            setattr(self, field, [line.strip() for line in getattr(self, field) if line.strip()])
        return self


def project_json(project: Project, listings: list[Property] = ()) -> dict:
    return {"id": str(project.id), "name": project.name, "developer": project.developer,
            "description": project.description, "payment_plan": project.payment_plan or [],
            "conditions": project.conditions or [], "extras": project.extras or [], "price_list": project.price_list,
            "price_valid_until": project.price_valid_until, "construction": project.construction,
            "agent_notes": project.agent_notes,
            "typologies": [{"id": str(p.id), "code": p.reference_code, "title": p.title, "status": p.status,
                            "price": p.price, "currency": p.currency, "units_available": len(for_sale(p)),
                            "units_total": len(p.units)} for p in listings]}


async def project_of_tenant(session: AsyncSession, tenant: Tenant, project_id: UUID) -> Project:
    project = await session.scalar(select(Project).where(Project.id == project_id, Project.tenant_id == tenant.id))
    if project is None:
        raise api_error(404, "project_not_found", "Proyecto no encontrado")
    return project


@router.get("/projects")
async def list_projects(tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    projects = list(await session.scalars(select(Project).where(Project.tenant_id == tenant.id).order_by(Project.name)))
    listings: dict = {}
    for prop in await session.scalars(select(Property).where(Property.project_id.in_([p.id for p in projects]))
                                      .order_by(Property.price)):
        listings.setdefault(prop.project_id, []).append(prop)
    return [project_json(project, listings.get(project.id, [])) for project in projects]


@router.post("/projects", status_code=201)
async def create_project(payload: ProjectIn, tenant: Tenant = Depends(current_tenant),
                         session: AsyncSession = Depends(get_session)):
    if await session.scalar(select(Project.id).where(Project.tenant_id == tenant.id, Project.name == payload.name)):
        raise api_error(409, "project_exists", "Ya hay un proyecto con ese nombre")
    project = Project(tenant_id=tenant.id, **payload.model_dump())
    session.add(project)
    await session.commit()
    return project_json(project)


@router.put("/projects/{project_id}")
async def update_project(project_id: UUID, payload: ProjectIn, tenant: Tenant = Depends(current_tenant),
                         session: AsyncSession = Depends(get_session)):
    """What every typology of the project shares: the bot reads it on the next message."""
    project = await project_of_tenant(session, tenant, project_id)
    for field, value in payload.model_dump().items():
        setattr(project, field, value)
    await session.commit()
    listings = list(await session.scalars(select(Property).where(Property.project_id == project.id)))
    return project_json(project, listings)


class UnitIn(BaseModel):
    code: str = Field(min_length=1, max_length=20)
    floor: int | None = Field(default=None, ge=-5, le=200)
    area_m2: float | None = Field(default=None, ge=0)
    terrace_m2: float | None = Field(default=None, ge=0)
    total_m2: float | None = Field(default=None, ge=0)
    orientation: str | None = Field(default=None, max_length=120)
    price: int | None = Field(default=None, ge=0)
    currency: Literal[CURRENCIES] = "USD"
    status: Literal[UNIT_STATUSES] = "disponible"
    payment: list[dict] = Field(default_factory=list, max_length=12)
    details: dict = Field(default_factory=dict)
    version: int = Field(ge=1)  # the listing's: a unit changes its price and status

    @model_validator(mode="after")
    def priced_when_for_sale(self):
        self.code = self.code.strip().upper()
        if self.status == "disponible" and not self.price:
            raise ValueError("Una unidad disponible necesita su precio.")
        return self


def apply_unit(session: AsyncSession, prop: Property, unit: PropertyUnit, data: UnitIn) -> None:
    for field in ("code", "floor", "area_m2", "terrace_m2", "total_m2", "orientation", "status", "payment", "details"):
        setattr(unit, field, getattr(data, field))
    set_price(session, prop, unit, data.price, data.currency)


async def units_changed(session: AsyncSession, prop: Property) -> dict:
    refresh_listing(session, prop, actor="panel")
    prop.version += 1
    await session.commit()
    buyer = await session.get(Lead, prop.buyer_lead_id) if prop.buyer_lead_id else None
    return full(prop, await shown_photos(session, prop), buyer)


@router.post("/properties/{property_id}/units", status_code=201)
async def add_unit(property_id: UUID, payload: UnitIn, tenant: Tenant = Depends(current_tenant),
                   session: AsyncSession = Depends(get_session)):
    """A unit of this typology. The listing's price ("desde"), area and status follow its units."""
    prop = await get_property(session, tenant, property_id)
    check_version(prop, payload.version)
    if any(unit.code == payload.code for unit in prop.units):
        raise api_error(409, "unit_exists", f"Ya hay una unidad {payload.code}")
    unit = PropertyUnit(property_id=prop.id, code=payload.code, sort_order=len(prop.units))
    prop.units.append(unit)
    apply_unit(session, prop, unit, payload)
    return await units_changed(session, prop)


@router.put("/properties/{property_id}/units/{unit_id}")
async def update_unit(property_id: UUID, unit_id: UUID, payload: UnitIn, tenant: Tenant = Depends(current_tenant),
                      session: AsyncSession = Depends(get_session)):
    """Reserved, sold, back for sale, a new price: a changed price is kept as that unit's price history."""
    prop = await get_property(session, tenant, property_id)
    check_version(prop, payload.version)
    unit = next((unit for unit in prop.units if unit.id == unit_id), None)
    if unit is None:
        raise api_error(404, "unit_not_found", "Unidad no encontrada")
    if any(other.code == payload.code and other.id != unit.id for other in prop.units):
        raise api_error(409, "unit_exists", f"Ya hay una unidad {payload.code}")
    apply_unit(session, prop, unit, payload)
    return await units_changed(session, prop)


@router.delete("/properties/{property_id}/units/{unit_id}")
async def remove_unit(property_id: UUID, unit_id: UUID, version: int, tenant: Tenant = Depends(current_tenant),
                      session: AsyncSession = Depends(get_session)):
    """Only for a unit loaded by mistake; a sold one is marked "vendida" instead."""
    prop = await get_property(session, tenant, property_id)
    check_version(prop, version)
    unit = next((unit for unit in prop.units if unit.id == unit_id), None)
    if unit is None:
        raise api_error(404, "unit_not_found", "Unidad no encontrada")
    prop.units.remove(unit)
    return await units_changed(session, prop)


@router.post("/properties/{property_id}/photos")
async def upload_photos(property_id: UUID, files: list[UploadFile] = File(...), tenant: Tenant = Depends(current_tenant),
                        session: AsyncSession = Depends(get_session)):
    prop = await get_property(session, tenant, property_id)
    rejected = await add_uploads(session, files, prop.reference_code, await photos_of(session, prop.id),
                                 prop.title, property_id=prop.id)
    await session.commit()
    return {"photos": [photo_json(m) for m in await photos_of(session, prop.id)], "rejected": rejected}


@router.post("/projects/{project_id}/photos")
async def upload_building_photos(project_id: UUID, files: list[UploadFile] = File(...),
                                 tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    """Photos of the building (its facade, its pool): every typology shows them."""
    project = await project_of_tenant(session, tenant, project_id)
    rejected = await add_uploads(session, files, building_code(project), await building_photos(session, project.id),
                                 project.name, project_id=project.id)
    await session.commit()
    return {"photos": [photo_json(m) for m in await building_photos(session, project.id)], "rejected": rejected}


async def add_uploads(session: AsyncSession, files: list[UploadFile], code: str, existing: list[PropertyMedia],
                      alt: str, **owner) -> list[str]:
    if len(files) > MAX_PHOTOS_PER_UPLOAD:
        raise api_error(400, "too_many_files", f"Subí hasta {MAX_PHOTOS_PER_UPLOAD} fotos por vez")
    order = max((m.sort_order for m in existing), default=0)
    rejected = []
    for upload in files:
        saved = save_uploaded_photo(code, await upload.read())
        if saved is None:
            rejected.append(upload.filename)
            continue
        path, phash = saved
        order += 1
        session.add(PropertyMedia(**owner, kind="photo", url=f"/photos/{path.name}", object_key=f"local/{path.name}",
                                  mime_type="image/jpeg", size_bytes=path.stat().st_size, alt_text=alt,
                                  sort_order=order, is_cover=not existing and order == 1, phash=phash))
    return rejected


async def photos_of(session: AsyncSession, property_id: UUID) -> list[PropertyMedia]:
    """A listing's own photos (not its building's), hidden ones included."""
    return list(await session.scalars(select(PropertyMedia).where(PropertyMedia.property_id == property_id,
                                                                  PropertyMedia.kind == "photo")
                                      .order_by(PropertyMedia.is_cover.desc(), PropertyMedia.sort_order,
                                                PropertyMedia.created_at)))


async def building_photos(session: AsyncSession, project_id: UUID) -> list[PropertyMedia]:
    return list(await session.scalars(select(PropertyMedia).where(PropertyMedia.project_id == project_id,
                                                                  PropertyMedia.kind == "photo")
                                      .order_by(PropertyMedia.is_cover.desc(), PropertyMedia.sort_order,
                                                PropertyMedia.created_at)))


async def section_of(session: AsyncSession, media: PropertyMedia) -> list[PropertyMedia]:
    """The photos of the section this one is in: its listing's own, or its building's."""
    if media.project_id:
        return await building_photos(session, media.project_id)
    return await photos_of(session, media.property_id)


def photo_json(media: PropertyMedia, main: set | frozenset = frozenset()) -> dict:
    return {"id": str(media.id), "url": media.url, "is_cover": media.is_cover, "featured": media.featured,
            "hidden": media.hidden, "tags": media.tags or [], "main": media.id in main,
            "what": (media.description or "")[:160]}


@router.get("/properties/{property_id}/photo-sections")
async def photo_sections(property_id: UUID, tenant: Tenant = Depends(current_tenant),
                         session: AsyncSession = Depends(get_session)):
    """Its photos by section, as the advisor checks them: the building's (when it has one), then each typology's;
    with their sets, the ⭐ main ones (chosen, or the ones the code would use) and what is missing."""
    prop = await get_property(session, tenant, property_id)
    project = project_of(prop)
    if project is None:
        own = await photos_of(session, prop.id)
        sections = [{"key": str(prop.id), "title": "Fotos", "code": prop.reference_code, "building": False,
                     "photos": own}]
        found = photo_sets.problems(own, prop.amenities or [])
        when, name = prop.photos_reviewed_at, prop.title
    else:
        typologies = list(await session.scalars(select(Property).where(Property.project_id == project.id)
                                                .order_by(Property.reference_code)))
        building = await building_photos(session, project.id)
        own = {p.id: await photos_of(session, p.id) for p in typologies}
        sections = [{"key": photo_sets.BUILDING, "title": "Edificio", "code": None, "building": True,
                     "photos": building}]
        sections += [{"key": str(p.id), "title": p.typology or p.title, "code": p.reference_code, "building": False,
                      "photos": own[p.id]} for p in typologies]
        amenities = sorted({a for p in typologies for a in p.amenities or []})
        found = photo_sets.problems(building + [m for photos in own.values() for m in photos], amenities, building,
                                    [(p.typology or p.title, own[p.id]) for p in typologies])
        when, name = project.photos_reviewed_at, project.name
    every = [m for section in sections for m in section["photos"]]
    for section in sections:
        main = {m.id for m in photo_sets.main_photos(section["photos"], section["building"])}
        section["photos"] = [photo_json(m, main) for m in photo_sets.in_order(section["photos"])]
    return {"name": name, "project_id": str(project.id) if project else None, "sections": sections,
            "problems": found, "reviewed": photo_sets.reviewed(when, every), "reviewed_at": when,
            "sets": [{"key": key, "name": label} for key, label in photo_sets.SETS.items()],
            "featured_max": photo_sets.FEATURED_MAX}


class PhotoChange(BaseModel):
    tags: list[str] | None = Field(default=None, max_length=6)
    featured: bool | None = None
    hidden: bool | None = None
    section: str | None = None  # move it: "edificio", or the id of another typology of the same building


@router.patch("/photos/{media_id}")
async def change_photo(media_id: UUID, payload: PhotoChange, tenant: Tenant = Depends(current_tenant),
                       session: AsyncSession = Depends(get_session)):
    media = await media_of_tenant(session, tenant, media_id)
    if payload.tags is not None:
        unknown = [tag for tag in payload.tags if tag not in photo_sets.SETS]
        if unknown:
            raise api_error(422, "unknown_set", f"No existe el conjunto {unknown[0]}")
        media.tags = list(dict.fromkeys(payload.tags))
    if payload.section is not None:
        await move_photo(session, tenant, media, payload.section)
    if payload.hidden is not None:
        media.hidden = payload.hidden
        if media.hidden:
            media.featured = False
            await pass_cover(session, media)
    if payload.featured:
        others = [m for m in await section_of(session, media) if m.featured and m.id != media.id]
        if len(others) >= photo_sets.FEATURED_MAX:
            raise api_error(422, "too_many_featured", f"Ya hay {photo_sets.FEATURED_MAX} principales en esta sección: "
                                                      "sacale la ⭐ a una primero")
        media.featured, media.hidden = True, False
    elif payload.featured is False:
        media.featured = False
    await session.commit()
    return photo_json(media)


async def move_photo(session: AsyncSession, tenant: Tenant, media: PropertyMedia, section: str) -> None:
    """To its building, or to another typology of the same building."""
    project_id = media.project_id or (await session.get(Property, media.property_id)).project_id
    if project_id is None:
        raise api_error(422, "no_building", "Esta propiedad no es parte de un edificio")
    if section == photo_sets.BUILDING:
        target = (project_id, None)
    else:
        try:
            prop = await get_property(session, tenant, UUID(section))
        except ValueError:
            raise api_error(422, "bad_section", "Sección desconocida") from None
        if prop.project_id != project_id:
            raise api_error(422, "other_building", "Solo se mueve entre las secciones del mismo edificio")
        target = (None, prop.id)
    if (media.project_id, media.property_id) == target:
        return
    await pass_cover(session, media)
    (media.project_id, media.property_id), media.is_cover, media.featured = target, False, False
    await session.flush()
    if not any(m.is_cover for m in await section_of(session, media)):
        media.is_cover = True


async def pass_cover(session: AsyncSession, media: PropertyMedia) -> None:
    """A cover that leaves its section (moved, hidden, deleted) hands it to the next visible photo there."""
    if not media.is_cover:
        return
    media.is_cover = False
    following = next((m for m in photo_sets.in_order(await section_of(session, media))
                      if m.id != media.id and not m.hidden), None)
    if following is not None:
        following.is_cover = True


@router.post("/properties/{property_id}/photos/reviewed")
async def photos_reviewed(property_id: UUID, tenant: Tenant = Depends(current_tenant),
                          session: AsyncSession = Depends(get_session)):
    """The advisor checked them: its building's for a typology."""
    prop = await get_property(session, tenant, property_id)
    owner = project_of(prop) or prop
    owner.photos_reviewed_at = datetime.now(UTC)
    await session.commit()
    return await photo_sections(property_id, tenant, session)


@router.post("/photos/{media_id}/cover")
async def make_cover(media_id: UUID, tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    media = await media_of_tenant(session, tenant, media_id)
    for other in await section_of(session, media):
        other.is_cover = other.id == media.id
    media.hidden = False
    await session.commit()
    return {"ok": True}


@router.delete("/photos/{media_id}", status_code=204)
async def delete_photo(media_id: UUID, tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    media = await media_of_tenant(session, tenant, media_id)
    path = local_file(media.url)
    await pass_cover(session, media)
    await session.delete(media)
    await session.commit()
    if path:
        path.unlink(missing_ok=True)


async def media_of_tenant(session: AsyncSession, tenant: Tenant, media_id: UUID) -> PropertyMedia:
    media = await session.scalar(photo_sets.of_tenant(tenant.id).where(PropertyMedia.id == media_id))
    if media is None:
        raise api_error(404, "photo_not_found", "Foto no encontrada")
    return media


# ---------- Properties offered by owners (the bot asks; the advisor decides) ----------

def offer_json(offer: SellerOffer, lead: Lead, documents: list[OfferDocument] | None = None) -> dict:
    data = {"id": str(offer.id), "status": offer.status, "summary": offer.summary, "operation": offer.operation,
            "property_type": offer.property_type, "city": offer.city, "neighborhood": offer.neighborhood,
            "bedrooms": offer.bedrooms, "area_m2": offer.area_m2, "price": offer.price, "currency": offer.currency,
            "details": offer.details, "created_at": offer.created_at, "decided_at": offer.decided_at,
            "decided_via": offer.decided_via, "owner_told": offer.client_told_at is not None, "kind": offer.kind,
            "owner": {"id": str(lead.id), "name": lead.name, "phone": lead.phone, "language": lead.language}}
    if offer.kind == "brochure":
        documents = documents or []
        data |= {"project": offer.project, "project_lines": seller_offers.project_lines(offer, documents),
                 "material": seller_offers.material_lines(offer, documents),
                 "documents": [{"id": str(d.id), "kind": d.kind, "file_name": d.file_name,
                                "label": seller_offers.document_label(d), "read_by": d.read_by,
                                "downloadable": d.stored_as is not None, "what": d.reading.get("que_es")}
                               for d in documents]}
        if offer.draft or offer.draft_status:
            data["draft"] = draft_json(offer)
    return data


DRAFT_STATUS = {"leyendo": "El bot lo está leyendo", "preguntando": "El bot le está preguntando al dueño lo que falta",
                "lista": "Listo para decidir", "cargada": "Cargado en el sistema", "fallo": "No se pudo cargar"}


def draft_json(offer: SellerOffer) -> dict:
    """Brochure, step 2: the project as it was read and completed, for the advisor to decide at a glance."""
    data = {"status": offer.draft_status, "status_text": DRAFT_STATUS.get(offer.draft_status or "", "")}
    draft = offer.draft
    if not draft:
        return data
    data |= {"mode": draft.get("mode") or "nuevo", "reused": seller_offers.reused_line(draft),
             "unverified": seller_offers.unverified_line(draft),
             # Units whose price may be another figure of the list: left out until the advisor includes them.
             "doubtful": [{"code": u["code"], "typology": u["typology"], "why": u["why"]}
                          for u in draft.get("doubtful", [])],
             "problems": draft.get("problems", [])[:10], "problem_count": len(draft.get("problems", [])),
             "loaded": draft.get("loaded")}
    if draft.get("mode"):  # a project already loaded: its new price list, or its brochure again
        return data | {"project": draft["spec"]["name"], "lines": seller_offers.change_lines(draft)}
    unknown, asked = set(draft.get("unknown", [])), draft.get("asked", {})
    return data | {
        "facts": seller_offers.draft_facts(draft), "typologies": seller_offers.draft_typologies(draft),
        "units": len(draft["units"]), "selling": sum(u["status"] == "disponible" and bool(u["price"]) for u in draft["units"]),
        "missing": [{"key": m.key, "label": m.label, "field": m.field,
                     "why": "el dueño no lo sabe" if m.key in unknown else "se lo estoy preguntando"
                     if asked.get(m.key) and offer.draft_status == "preguntando" else ""}
                    for m in missing(draft)],
        "settled": len(draft.get("settled", [])),
        "photos": [{"file": photo["file"], "what": photo["muestra"], "typology": photo.get("tipologia"),
                    "url": f"/offers/{offer.id}/photos/{photo['file']}"} for photo in draft.get("photos", [])][:12]}


@router.get("/offers")
async def list_offers(status: str | None = None, tenant: Tenant = Depends(current_tenant),
                      session: AsyncSession = Depends(get_session)):
    """Properties owners offered through the bot, the newest first; `status` filters (pendiente, aceptada, rechazada)."""
    stmt = select(SellerOffer, Lead).join(Lead, Lead.id == SellerOffer.lead_id).where(SellerOffer.tenant_id == tenant.id)
    if status in SELLER_OFFER_STATUSES:
        stmt = stmt.where(SellerOffer.status == status)
    rows = (await session.execute(stmt.order_by(SellerOffer.created_at.desc()).limit(200))).all()
    documents: dict = {}
    brochures = [offer.id for offer, _ in rows if offer.kind == "brochure"]
    if brochures:
        for document in await session.scalars(select(OfferDocument).where(OfferDocument.offer_id.in_(brochures))
                                              .order_by(OfferDocument.created_at)):
            documents.setdefault(document.offer_id, []).append(document)
    return [offer_json(offer, lead, documents.get(offer.id)) for offer, lead in rows]


@router.get("/offers/{offer_id}/documents/{document_id}")
async def offer_document(offer_id: UUID, document_id: UUID, tenant: Tenant = Depends(current_tenant),
                         session: AsyncSession = Depends(get_session)):
    """A brochure's PDF, for the advisor (only with the panel key: the files are never public)."""
    document = await session.scalar(select(OfferDocument).where(OfferDocument.id == document_id,
                                                                OfferDocument.offer_id == offer_id,
                                                                OfferDocument.tenant_id == tenant.id))
    path = stored_file(document.stored_as) if document else None
    if path is None:
        raise api_error(404, "document_not_found", "No tengo ese PDF guardado (si no lo pude bajar, está en Telegram)")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"  # a PDF, an Excel, a photo
    return FileResponse(path, media_type=media_type, filename=document.file_name, content_disposition_type="inline")


class OfferDecision(BaseModel):
    accept: bool


class DraftAnswer(BaseModel):
    key: str = Field(max_length=120)
    value: str = Field(min_length=1, max_length=500)


PIN = re.compile(r"^\s*(-?\d{1,2}\.\d+)\s*,\s*(-?\d{1,3}\.\d+)\s*$")


@router.get("/offers/{offer_id}/photos/{name}")
async def offer_photo(offer_id: UUID, name: str, tenant: Tenant = Depends(current_tenant),
                      session: AsyncSession = Depends(get_session)):
    """A photo taken out of a brochure, for the advisor (private until the project is accepted and loaded)."""
    offer = await session.scalar(select(SellerOffer).where(SellerOffer.id == offer_id, SellerOffer.tenant_id == tenant.id))
    folder = drafts_folder(offer_id).resolve()
    path = (folder / name).resolve()
    if offer is None or path.parent != folder or not path.is_file():
        raise api_error(404, "photo_not_found", "No tengo esa foto")
    return FileResponse(path, media_type="image/jpeg")


@router.post("/offers/{offer_id}/draft")
async def complete_draft(offer_id: UUID, payload: DraftAnswer, tenant: Tenant = Depends(current_tenant),
                         session: AsyncSession = Depends(get_session)):
    """The advisor fills in what the brochure did not say and its sender did not know, as the sender would answer:
    "junio 2028", "Cresia", an address or "-25.51, -54.61". Key "unidad:<code>": a unit set aside for its price,
    checked by the advisor against the PDF, is loaded with the rest."""
    offer = await session.scalar(select(SellerOffer).where(SellerOffer.id == offer_id, SellerOffer.tenant_id == tenant.id)
                                 .with_for_update())
    if offer is None or not offer.draft:
        raise api_error(404, "offer_not_found", "No encontré ese proyecto")
    if offer.status != "pendiente":
        raise api_error(409, "already_decided", "Ese proyecto ya se decidió")
    if payload.key.startswith("unidad:"):
        draft = dict(offer.draft)
        if not include(draft, payload.key.removeprefix("unidad:")):
            raise api_error(422, "not_doubtful", "Esa unidad ya está incluida")
        if draft.get("mode") == "actualizar":
            draft["changes"] = await project_update.current_changes(session, draft)
        offer.draft = draft
        flag_modified(offer, "draft")
        await session.commit()
        return offer_json(offer, await session.get(Lead, offer.lead_id), await seller_offers.documents_of(session, offer.id))
    if payload.key not in {m.key for m in missing(offer.draft)}:
        raise api_error(422, "not_missing", "Ese dato ya está completo")
    pin = PIN.match(payload.value)
    draft = dict(offer.draft)
    draft["unknown"] = [key for key in draft.get("unknown", []) if key != payload.key]
    result = await apply_answer(draft, payload.key, payload.value, datetime.now(UTC).date(),
                                GoogleMapsClient.from_settings(),
                                (float(pin.group(1)), float(pin.group(2))) if pin else None)
    if result != "ok":
        raise api_error(422, "not_understood", "No lo entendí: escribilo como en el ejemplo")
    offer.draft = draft
    flag_modified(offer, "draft")
    await session.commit()
    lead = await session.get(Lead, offer.lead_id)
    return offer_json(offer, lead, await seller_offers.documents_of(session, offer.id))


@router.post("/offers/{offer_id}/decision")
async def decide_offer(offer_id: UUID, payload: OfferDecision, tenant: Tenant = Depends(current_tenant),
                       session: AsyncSession = Depends(get_session)):
    """The advisor accepts or declines it. The Telegram worker tells the owner within seconds; accepted, the advisor
    gets the owner's number on Telegram (asked for if the bot does not have it)."""
    offer, status = await seller_offers.decide(session, tenant.id, offer_id, payload.accept, via="panel")
    if status == "not_found":
        raise api_error(404, "offer_not_found", "No encontré esa propiedad ofrecida")
    if status == "already":
        raise api_error(409, "offer_decided", "Ya se decidió (en el panel o en Telegram). Recargá la página.")
    await session.commit()
    return offer_json(offer, await session.get(Lead, offer.lead_id), await seller_offers.documents_of(session, offer.id))


@router.get("/leads")
async def list_leads(q: str | None = None, tenant: Tenant = Depends(current_tenant),
                     session: AsyncSession = Depends(get_session)):
    """Clients the bot created from conversations, with what they bought (if anything)."""
    stmt = select(Lead).where(Lead.tenant_id == tenant.id)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(Lead.name.ilike(pattern), Lead.phone.ilike(pattern)))
    leads = list(await session.scalars(stmt.order_by(func.coalesce(Lead.last_contact_at, Lead.created_at).desc()).limit(300)))
    bought: dict = {}
    for lead_id, code, title, status in await session.execute(
            select(Property.buyer_lead_id, Property.reference_code, Property.title, Property.status)
            .where(Property.buyer_lead_id.in_([lead.id for lead in leads]))):
        bought.setdefault(lead_id, []).append({"code": code, "title": title, "status": status})
    visits: dict = dict(list(await session.execute(
        select(Visit.lead_id, func.count()).where(Visit.lead_id.in_([lead.id for lead in leads])).group_by(Visit.lead_id))))
    return [{"id": str(lead.id), "name": lead.name, "phone": lead.phone, "channel": lead.source_channel,
             "intent": lead.intent, "stage": lead.stage, "created_at": lead.created_at,
             "last_contact_at": lead.last_contact_at, "visits": visits.get(lead.id, 0),
             "closed": bought.get(lead.id, [])} for lead in leads]


# ---------- Client profile (RECOMMENDER.md, phase 1) ----------

class NoteIn(BaseModel):
    category: Literal[NOTE_CATEGORIES]
    topic: Literal[NOTE_TOPICS] = "otro"
    text: str = Field(min_length=2, max_length=300)


async def lead_of_tenant(session: AsyncSession, tenant: Tenant, lead_id: UUID) -> Lead:
    lead = await session.scalar(select(Lead).where(Lead.id == lead_id, Lead.tenant_id == tenant.id))
    if lead is None:
        raise api_error(404, "lead_not_found", "Cliente no encontrado")
    return lead


async def note_of_tenant(session: AsyncSession, tenant: Tenant, note_id: UUID) -> LeadNote:
    note = await session.scalar(select(LeadNote).join(Lead, Lead.id == LeadNote.lead_id)
                                .where(LeadNote.id == note_id, Lead.tenant_id == tenant.id))
    if note is None or note.status != "activa":
        raise api_error(404, "note_not_found", "Nota no encontrada")
    return note


def note_json(note: LeadNote) -> dict:
    return {"id": str(note.id), "category": note.category, "topic": note.topic, "text": note.text,
            "quote": note.quote, "origin": note.origin, "confidence": round(note.confidence, 2),
            "times_confirmed": note.times_confirmed, "status": note.status, "created_at": note.created_at,
            "last_confirmed_at": note.last_confirmed_at}


@router.get("/leads/{lead_id}/profile")
async def lead_profile(lead_id: UUID, tenant: Tenant = Depends(current_tenant),
                       session: AsyncSession = Depends(get_session)):
    """What we know about the client's taste: the summary, every active note with its proof, the notes that changed,
    what they did with each listing, and whether they accepted to be written to."""
    lead = await lead_of_tenant(session, tenant, lead_id)
    profile = await session.get(LeadProfile, lead.id)
    history = await session.scalars(select(LeadNote).where(LeadNote.lead_id == lead.id, LeadNote.status != "activa")
                                    .order_by(LeadNote.created_at.desc()).limit(30))
    signals = await behaviour(session, lead.id, datetime.now(UTC))
    return {
        "lead": {"id": str(lead.id), "name": lead.name, "phone": lead.phone, "language": lead.language,
                 "consent": lead.marketing_consent, "consent_at": lead.consent_at,
                 "consent_evidence": lead.consent_evidence, "last_contact_at": lead.last_contact_at,
                 "outreach_mode": lead.outreach_mode, "cold_at": lead.outreach_cold_at},
        "summary": profile.summary if profile else "",
        "read_until": profile.processed_until if profile else None,
        "notes": [note_json(note) for note in await active_notes(session, lead.id)],
        "history": [note_json(note) for note in history],
        "signals": [{"code": item.code, "title": item.title, "done": item.counts, "details": item.details,
                     "weight": item.weight, "last_at": item.last_at} for item in signals],
    }


@router.post("/leads/{lead_id}/notes", status_code=201)
async def add_note(lead_id: UUID, payload: NoteIn, tenant: Tenant = Depends(current_tenant),
                   session: AsyncSession = Depends(get_session)):
    """An agent's note: always believed, and never changed or removed by the note taker."""
    lead = await lead_of_tenant(session, tenant, lead_id)
    note = await agent_note(session, lead.id, payload.category, payload.topic, payload.text, datetime.now(UTC))
    await session.commit()
    return note_json(note)


@router.put("/notes/{note_id}")
async def edit_note(note_id: UUID, payload: NoteIn, tenant: Tenant = Depends(current_tenant),
                    session: AsyncSession = Depends(get_session)):
    """Correcting a note replaces it with the agent's version; the old one stays in the history."""
    old = await note_of_tenant(session, tenant, note_id)
    note = await agent_note(session, old.lead_id, payload.category, payload.topic, payload.text, datetime.now(UTC),
                            replaces=old)
    await session.commit()
    return note_json(note)


@router.delete("/notes/{note_id}", status_code=204)
async def remove_note(note_id: UUID, tenant: Tenant = Depends(current_tenant),
                      session: AsyncSession = Depends(get_session)):
    note = await note_of_tenant(session, tenant, note_id)
    await agent_remove(session, note)
    await session.commit()


# ---------- Matches (RECOMMENDER.md, phase 2) ----------

SHOWN_MATCHES = ("suggested", "weak", "candidate", "rejected")


def match_json(match: Match, codes: dict[str, str] | None = None) -> dict:
    details = match.details or {}
    crowd = details.get("crowd") or {}
    return {"id": str(match.id), "status": match.status, "judge_score": match.judge_score,
            "code_score": round(match.code_score, 3), "taste": round(match.taste, 3), "rank_score": match.rank_score,
            "parts": details.get("parts", {}), "closest_notes": details.get("notes", []),
            "verdicts": match.verdicts or [], "for_agent": match.for_agent, "for_client": match.for_client,
            "judged_at": match.judged_at, "agent_label": match.agent_label, "agent_reason": match.agent_reason,
            # phase 5, only as counts: never another client's name or chat
            "crowd": {"score": crowd.get("crowd"), "clients": crowd.get("support", 0),
                      "also_liked": crowd.get("also_support", 0),
                      "because_of": (codes or {}).get(crowd.get("example") or "")} if crowd else None,
            "looks_like": (codes or {}).get(details.get("style_like") or "")}


async def related_codes(session: AsyncSession, matches: list[Match]) -> dict[str, str]:
    """Reference codes of the listings a match's "why" mentions (the liked listing it looks like)."""
    ids = {UUID(value) for match in matches for value in (
        (match.details or {}).get("style_like"), ((match.details or {}).get("crowd") or {}).get("example")) if value}
    if not ids:
        return {}
    return {str(pid): code for pid, code in await session.execute(
        select(Property.id, Property.reference_code).where(Property.id.in_(ids)))}


def best_first(match: Match) -> tuple:
    return (match.status == "rejected", match.judge_score is None, -(match.judge_score or 0), -match.code_score)


@router.get("/leads/{lead_id}/matches")
async def lead_matches(lead_id: UUID, tenant: Tenant = Depends(current_tenant),
                       session: AsyncSession = Depends(get_session)):
    """"Para este cliente": listings that may suit them, the judged ones first, best first."""
    lead = await lead_of_tenant(session, tenant, lead_id)
    rows = (await session.execute(select(Match, Property).join(Property, Property.id == Match.property_id)
                                  .where(Match.lead_id == lead.id, Match.status.in_(SHOWN_MATCHES)))).all()
    codes = await related_codes(session, [match for match, _ in rows])
    return [match_json(match, codes) | {"property": {"id": str(prop.id), "code": prop.reference_code, "title": prop.title,
                                              "price": prop.price, "currency": prop.currency, "city": prop.city}}
            for match, prop in sorted(rows, key=lambda row: best_first(row[0]))]


@router.get("/properties/{property_id}/matches")
async def property_matches(property_id: UUID, tenant: Tenant = Depends(current_tenant),
                           session: AsyncSession = Depends(get_session)):
    """"Le puede gustar a…": clients this listing may suit, with whether they accepted to be written to."""
    prop = await get_property(session, tenant, property_id)
    rows = (await session.execute(select(Match, Lead).join(Lead, Lead.id == Match.lead_id)
                                  .where(Match.property_id == prop.id, Match.status.in_(SHOWN_MATCHES)))).all()
    codes = await related_codes(session, [match for match, _ in rows])
    return [match_json(match, codes) | {"lead": {"id": str(lead.id), "name": lead.name, "phone": lead.phone,
                                          "consent": lead.marketing_consent, "language": lead.language}}
            for match, lead in sorted(rows, key=lambda row: best_first(row[0]))]


class Feedback(BaseModel):
    label: Literal["up", "down"]
    reason: str | None = Field(default=None, max_length=300)


async def match_of_tenant(session: AsyncSession, tenant: Tenant, match_id: UUID) -> Match:
    match = await session.scalar(select(Match).where(Match.id == match_id, Match.tenant_id == tenant.id))
    if match is None:
        raise api_error(404, "match_not_found", "Sugerencia no encontrada")
    return match


@router.post("/matches/{match_id}/feedback")
async def match_feedback(match_id: UUID, payload: Feedback, tenant: Tenant = Depends(current_tenant),
                         session: AsyncSession = Depends(get_session)):
    """An agent's 👍 (it may be offered to the client) or 👎 (never; its reason goes into the client's profile).
    Both are kept as labels the recommender learns from (RECOMMENDER.md, phase 4)."""
    match = await match_of_tenant(session, tenant, match_id)
    await label_match(session, match, payload.label, payload.reason, datetime.now(UTC))
    await session.commit()
    return match_json(match)


@router.post("/matches/{match_id}/dismiss")
async def dismiss_match(match_id: UUID, tenant: Tenant = Depends(current_tenant),
                        session: AsyncSession = Depends(get_session)):
    """The same as a 👎 without a reason: it is not suggested again."""
    match = await match_of_tenant(session, tenant, match_id)
    await label_match(session, match, "down", None, datetime.now(UTC))
    await session.commit()
    return match_json(match)


# ---------- Messages to quiet clients (RECOMMENDER.md, phase 3) ----------

class RulesIn(BaseModel):
    automatic: bool
    silence_days: int = Field(ge=1, le=365)
    gap_days: int = Field(ge=1, le=365)
    retry_days: int = Field(ge=1, le=365)
    max_unanswered: int = Field(ge=1, le=10)
    answer_days: int = Field(ge=1, le=60)
    start_hour: int = Field(ge=0, le=23)
    end_hour: int = Field(ge=1, le=24)
    daily_cap: int = Field(ge=0, le=1000)
    min_score: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def _hours(self):
        if self.start_hour >= self.end_hour:
            raise ValueError("El horario de inicio tiene que ser antes del de fin")
        return self


class OpportunityText(BaseModel):
    text: str = Field(min_length=5, max_length=2000)


class OutreachMode(BaseModel):
    mode: Literal[OUTREACH_MODES]
    warm_again: bool = False  # take the client out of "frío"


RULE_FIELDS = tuple(RulesIn.model_fields)


@router.get("/outreach/settings")
async def outreach_rules(tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    rules = await outreach.settings_of(session, tenant.id)
    await session.commit()
    return {name: getattr(rules, name) for name in RULE_FIELDS}


@router.put("/outreach/settings")
async def save_outreach_rules(payload: RulesIn, tenant: Tenant = Depends(current_tenant),
                              session: AsyncSession = Depends(get_session)):
    rules = await outreach.settings_of(session, tenant.id)
    for name in RULE_FIELDS:
        setattr(rules, name, getattr(payload, name))
    await session.commit()
    return {name: getattr(rules, name) for name in RULE_FIELDS}


def opportunity_json(opportunity: Opportunity, lead: Lead, listing: Property | None, reference: Property | None) -> dict:
    return {"id": str(opportunity.id), "kind": opportunity.kind, "status": opportunity.status,
            "text": opportunity.text, "facts": opportunity.facts, "created_by": opportunity.created_by,
            "edited": opportunity.edited, "created_at": opportunity.created_at, "sent_at": opportunity.sent_at,
            "sent_by": opportunity.sent_by, "outcome": opportunity.outcome,
            "lead": {"id": str(lead.id), "name": lead.name, "consent": lead.marketing_consent,
                     "mode": lead.outreach_mode, "language": lead.language},
            "listing": {"id": str(listing.id), "code": listing.reference_code, "title": listing.title,
                        "price": listing.price, "currency": listing.currency} if listing else None,
            "reference": {"code": reference.reference_code, "title": reference.title} if reference else None}


async def opportunities_json(session: AsyncSession, query) -> list[dict]:
    found = []
    for opportunity, lead in (await session.execute(query)).all():
        listing = await session.get(Property, opportunity.property_id) if opportunity.property_id else None
        reference = (await session.get(Property, opportunity.reference_property_id)
                     if opportunity.reference_property_id else None)
        found.append(opportunity_json(opportunity, lead, listing, reference))
    return found


@router.get("/opportunities")
async def list_opportunities(status: Literal["waiting", "sent", "all"] = "waiting", tenant: Tenant = Depends(current_tenant),
                             session: AsyncSession = Depends(get_session)):
    """"Oportunidades": messages waiting for an agent (or for their hour), or the ones already sent."""
    statuses = {"waiting": ("pending", "queued", "failed"), "sent": ("sent",),
                "all": ("pending", "queued", "failed", "sent", "dismissed", "expired")}[status]
    order = Opportunity.created_at.desc() if status != "sent" else Opportunity.sent_at.desc()
    return await opportunities_json(session, select(Opportunity, Lead).join(Lead, Lead.id == Opportunity.lead_id)
                                    .where(Opportunity.tenant_id == tenant.id, Opportunity.status.in_(statuses))
                                    .order_by(order).limit(200))


async def opportunity_of_tenant(session: AsyncSession, tenant: Tenant, opportunity_id: UUID) -> Opportunity:
    opportunity = await session.scalar(select(Opportunity).where(Opportunity.id == opportunity_id,
                                                                 Opportunity.tenant_id == tenant.id))
    if opportunity is None:
        raise api_error(404, "opportunity_not_found", "Mensaje no encontrado")
    return opportunity


@router.put("/opportunities/{opportunity_id}")
async def edit_opportunity(opportunity_id: UUID, payload: OpportunityText, tenant: Tenant = Depends(current_tenant),
                           session: AsyncSession = Depends(get_session)):
    """The agent rewrites the message before sending it (how to stop is added back if they remove it)."""
    opportunity = await opportunity_of_tenant(session, tenant, opportunity_id)
    if opportunity.status not in ("pending", "failed"):
        raise api_error(409, "opportunity_not_editable", "Este mensaje ya no se puede editar")
    lead = await session.get(Lead, opportunity.lead_id)
    opportunity.text, opportunity.edited = outreach.with_footer(payload.text.strip(), lead), True
    await session.commit()
    return {"text": opportunity.text}


@router.post("/opportunities/{opportunity_id}/send")
async def send_opportunity(opportunity_id: UUID, tenant: Tenant = Depends(current_tenant),
                           session: AsyncSession = Depends(get_session)):
    """Queued: the recommender worker sends it within a minute, after checking once more that the client said yes."""
    opportunity = await opportunity_of_tenant(session, tenant, opportunity_id)
    lead = await session.get(Lead, opportunity.lead_id)
    if lead.marketing_consent != "opted_in":
        raise api_error(409, "no_consent", "El cliente no aceptó que le escribamos: no se le puede mandar")
    if opportunity.status not in ("pending", "failed"):
        raise api_error(409, "opportunity_not_pending", "Este mensaje ya fue enviado o descartado")
    opportunity.status, opportunity.sent_by = "queued", "panel"
    await session.commit()
    return {"status": opportunity.status}


class Dismissal(BaseModel):
    reason: str | None = Field(default=None, max_length=300)


@router.post("/opportunities/{opportunity_id}/dismiss")
async def dismiss_opportunity(opportunity_id: UUID, payload: Dismissal | None = None,
                              tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    """Not sent. About a suggested listing, it also counts as a 👎 on it, with the agent's reason."""
    opportunity = await opportunity_of_tenant(session, tenant, opportunity_id)
    if opportunity.status in ("pending", "queued", "failed"):
        opportunity.status = "dismissed"
        if opportunity.match_id and (match := await session.get(Match, opportunity.match_id)):
            await label_match(session, match, "down", payload.reason if payload else None, datetime.now(UTC))
        await session.commit()
    return {"status": opportunity.status}


@router.get("/metrics")
async def recommender_metrics(days: int = 30, tenant: Tenant = Depends(current_tenant),
                              session: AsyncSession = Depends(get_session)):
    """Resultados: messages and what clients did, agents' 👍/👎 against the judge, the work done, and the AI cost."""
    result = await metrics.summary(session, tenant.id, datetime.now(UTC), max(1, min(days, 365)))
    await session.commit()  # the agency's rules may have just been created with their defaults
    return result


@router.get("/ranker")
async def ranker_status(tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    """The trained ranker (RECOMMENDER.md, phase 5): what orders the suggestions now, and why."""
    return await metrics.ranker_status(session, tenant.id)


@router.post("/ranker/train")
async def ranker_train(tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    """Trains a new version now instead of waiting for the daily one. It only takes over if it proves better."""
    row = await ranker.train(session, tenant.id, datetime.now(UTC))
    return await metrics.ranker_status(session, tenant.id) | {"trained": row is not None}


SUGGESTION_FLOOR = 50   # a judged listing below this is not worth a message
SUGGESTIONS_PER_CLIENT = 4
SIGNAL_WORDS = {"detalle": "pidió los datos", "fotos": "pidió las fotos", "pregunta": "preguntó", "visita": "pidió visita",
                "web": "la abrió en el catálogo", "foto_cliente": "mandó una foto", "parecidas": "pidió parecidas"}


ABBREVIATIONS = {"avda", "av", "esq", "dr", "dra", "sr", "sra", "gral", "cnel", "tte", "pdte", "nro", "sta", "sto"}


def first_sentence(text: str | None, limit: int = 160) -> str:
    """Up to the first period that ends a sentence ("Avda. Los Lapachos" goes on)."""
    text = text or ""
    for found in re.finditer(r"\.\s", text):
        word = text[:found.start()].rsplit(" ", 1)[-1].lower()
        if word not in ABBREVIATIONS:
            text = text[:found.start()]
            break
    sentence = text.rstrip(".")
    return sentence if len(sentence) <= limit else sentence[:limit].rsplit(" ", 1)[0] + "…"


async def last_seen(session: AsyncSession, lead_ids: list[UUID]) -> dict[UUID, dict]:
    """The listing each client did something with most recently (asked, looked at its photos…), not just one shown in
    a list."""
    rows = await session.execute(
        select(LeadSignal.lead_id, LeadSignal.kind, LeadSignal.created_at, Property)
        .join(Property, Property.id == LeadSignal.property_id)
        .where(LeadSignal.lead_id.in_(lead_ids), LeadSignal.kind.in_(SIGNAL_WORDS))
        .order_by(LeadSignal.created_at.desc()))
    found: dict[UUID, dict] = {}
    for lead_id, kind, at, prop in rows:  # the newest first: each client's first row is their last one
        found.setdefault(lead_id, {"code": prop.reference_code, "title": prop.title, "price": prop.price,
                                   "from": bool(units_of(prop)),
                                   "currency": prop.currency, "stage": prop.stage, "about": first_sentence(prop.description),
                                   "did": SIGNAL_WORDS[kind], "when": at})
    return found


@router.get("/suggestions")
async def suggestions(tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    """"Oportunidades", one row per client: what they looked at last, and the listings the AI would suggest to them
    (up to four, best first, not offered yet). A message also goes on its own when the client went quiet for the rules'
    days and a suggestion reaches the rules' minimum score; each row says when."""
    rules = await outreach.settings_of(session, tenant.id)
    now = datetime.now(UTC)
    rows = (await session.execute(
        select(Match, Lead, Property).join(Lead, Lead.id == Match.lead_id).join(Property, Property.id == Match.property_id)
        .where(Match.tenant_id == tenant.id, Match.status.in_(("suggested", "weak")), Property.status == "disponible",
               Match.judge_score >= SUGGESTION_FLOOR)
        .order_by(Match.judge_score.desc(), Match.code_score.desc()))).all()
    offered = {(lead_id, property_id) for lead_id, property_id in await session.execute(
        select(Opportunity.lead_id, Opportunity.property_id).where(Opportunity.tenant_id == tenant.id,
                                                                   Opportunity.status.in_(("pending", "queued", "sent"))))}
    clients: dict[UUID, dict] = {}
    for match, lead, prop in rows:
        if (lead.id, prop.id) in offered:
            continue
        row = clients.setdefault(lead.id, {"lead": {"id": str(lead.id), "name": lead.name, "phone": lead.phone,
                                                    "consent": lead.marketing_consent}, "suggestions": []})
        if len(row["suggestions"]) < SUGGESTIONS_PER_CLIENT:
            row["suggestions"].append({"match_id": str(match.id), "code": prop.reference_code, "title": prop.title,
                                       "score": match.judge_score, "for_client": match.for_client,
                                       "reaches_score": match.judge_score >= rules.min_score})
    seen = await last_seen(session, list(clients))
    for lead_id, row in clients.items():
        lead = await session.get(Lead, lead_id)
        reason = await outreach.why_not(session, lead, rules, now)
        row |= {"last_seen": seen.get(lead_id), "waiting_for": reason, "min_score": rules.min_score,
                "on_its_own_from": (lead.last_contact_at + timedelta(days=rules.silence_days)
                                    if reason == "habló hace poco" and lead.last_contact_at else None)}
    return list(clients.values())


async def suggestion_of_tenant(session: AsyncSession, tenant: Tenant, match_id: UUID) -> Match:
    match = await session.scalar(select(Match).where(Match.id == match_id, Match.tenant_id == tenant.id))
    if match is None:
        raise api_error(404, "match_not_found", "Sugerencia no encontrada")
    return match


async def may_send(session: AsyncSession, lead: Lead) -> None:
    if lead.marketing_consent != "opted_in":
        raise api_error(409, "no_consent", "El cliente no aceptó que le escribamos: no se le puede mandar")
    if await session.scalar(select(Opportunity.id).where(Opportunity.lead_id == lead.id,
                                                         Opportunity.status.in_(("pending", "queued"))).limit(1)):
        raise api_error(409, "already_waiting", "Este cliente ya tiene un mensaje esperando en «Para enviar»: envialo "
                                                "o descartalo primero")


@router.get("/matches/{match_id}/preview")
async def suggestion_preview(match_id: UUID, tenant: Tenant = Depends(current_tenant),
                             session: AsyncSession = Depends(get_session)):
    """What the listing is and the message exactly as the client would get it, before anything is created."""
    match = await suggestion_of_tenant(session, tenant, match_id)
    lead = await session.get(Lead, match.lead_id)
    prop = await session.get(Property, match.property_id)
    photos = await photos_of(session, prop.id)
    return {"text": await outreach.preview(session, match, datetime.now(UTC)), "score": match.judge_score,
            "for_agent": match.for_agent, "lead": {"id": str(lead.id), "name": lead.name},
            "property": {"code": prop.reference_code, "title": prop.title, "price": prop.price, "currency": prop.currency,
                         "stage": prop.stage, "units": len(for_sale(prop)) if units_of(prop) else None,
                         "about": first_sentence(prop.description, 220), "photo": photos[0].url if photos else None}}


class SuggestionSend(BaseModel):
    text: str | None = Field(default=None, min_length=10, max_length=3000)  # the agent's edit, if they changed it


@router.post("/matches/{match_id}/send")
async def send_suggestion(match_id: UUID, payload: SuggestionSend | None = None, tenant: Tenant = Depends(current_tenant),
                          session: AsyncSession = Depends(get_session)):
    """Sends it now: the message is written down (Oportunidades → Enviados) and the recommender worker sends it within
    a minute. The suggestion leaves the table, so nobody wonders whether it went."""
    match = await suggestion_of_tenant(session, tenant, match_id)
    lead = await session.get(Lead, match.lead_id)
    await may_send(session, lead)
    opportunity = await outreach.from_match(session, match, datetime.now(UTC))
    if payload and payload.text and payload.text.strip() != opportunity.text.strip():
        opportunity.text, opportunity.edited = outreach.with_footer(payload.text.strip(), lead), True
    opportunity.status, opportunity.sent_by = "queued", "panel"
    await session.commit()
    return {"status": opportunity.status, "opportunity_id": str(opportunity.id)}


@router.post("/matches/{match_id}/opportunity", status_code=201)
async def opportunity_from_match(match_id: UUID, tenant: Tenant = Depends(current_tenant),
                                 session: AsyncSession = Depends(get_session)):
    """From "Le puede gustar a…": a message offering this listing to this client, for the agent to review and send."""
    match = await session.scalar(select(Match).where(Match.id == match_id, Match.tenant_id == tenant.id))
    if match is None:
        raise api_error(404, "match_not_found", "Sugerencia no encontrada")
    lead = await session.get(Lead, match.lead_id)
    await may_send(session, lead)
    opportunity = await outreach.from_match(session, match, datetime.now(UTC))
    await session.commit()
    prop = await session.get(Property, match.property_id)
    reference = await session.get(Property, opportunity.reference_property_id) if opportunity.reference_property_id else None
    return opportunity_json(opportunity, lead, prop, reference)


@router.put("/leads/{lead_id}/outreach")
async def set_outreach_mode(lead_id: UUID, payload: OutreachMode, tenant: Tenant = Depends(current_tenant),
                            session: AsyncSession = Depends(get_session)):
    lead = await lead_of_tenant(session, tenant, lead_id)
    lead.outreach_mode = payload.mode
    if payload.warm_again:
        lead.outreach_cold_at = None
    await session.commit()
    return {"mode": lead.outreach_mode, "cold_at": lead.outreach_cold_at}


@router.get("/leads/{lead_id}/opportunities")
async def lead_opportunities(lead_id: UUID, tenant: Tenant = Depends(current_tenant),
                             session: AsyncSession = Depends(get_session)):
    """The messages written to this client on our own, and what happened with each."""
    lead = await lead_of_tenant(session, tenant, lead_id)
    return await opportunities_json(session, select(Opportunity, Lead).join(Lead, Lead.id == Opportunity.lead_id)
                                    .where(Opportunity.lead_id == lead.id)
                                    .order_by(Opportunity.created_at.desc()).limit(50))


# ---------- Calidad: what went wrong in the chats (services/quality.py) ----------

class Resolution(BaseModel):
    signal: str = Field(max_length=20)


@router.get("/quality")
async def quality_report(days: int = 7, tenant: Tenant = Depends(current_tenant),
                         session: AsyncSession = Depends(get_session)):
    """The turns of the last `days` with a problem not marked fixed, and how many of each kind."""
    return await quality.report(session, tenant.id, datetime.now(UTC), min(max(days, 1), 90))


@router.post("/quality/resolve")
async def quality_resolve(payload: Resolution, tenant: Tenant = Depends(current_tenant),
                          session: AsyncSession = Depends(get_session)):
    """One kind of problem marked fixed (after the code was changed): a new turn with it shows again."""
    if payload.signal not in quality.SIGNALS:
        raise api_error(422, "unknown_signal", "No conozco ese problema")
    return {"marked": await quality.resolve(session, tenant.id, payload.signal, datetime.now(UTC))}


@router.get("/leads/{lead_id}/chat")
async def lead_chat(lead_id: UUID, tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    """The client's chat as it went: what they wrote and what the bot answered, turn by turn."""
    lead = await lead_of_tenant(session, tenant, lead_id)
    return {"lead": {"id": str(lead.id), "name": lead.name}, "turns": await quality.chat_of(session, tenant.id, lead.id)}


# ---------- What the bot learned from the advisor (services/knowledge.py) ----------

class LearnedIn(BaseModel):
    answer: str = Field(min_length=2, max_length=2000)


async def learned_of_tenant(session: AsyncSession, tenant: Tenant, learned_id: UUID) -> LearnedAnswer:
    learned = await session.scalar(select(LearnedAnswer).where(LearnedAnswer.id == learned_id,
                                                               LearnedAnswer.tenant_id == tenant.id,
                                                               LearnedAnswer.status == "activa"))
    if learned is None:
        raise api_error(404, "learned_not_found", "No encontré esa respuesta")
    return learned


@router.get("/learned")
async def learned_answers(tenant: Tenant = Depends(current_tenant), session: AsyncSession = Depends(get_session)):
    """The answers the advisor kept for the bot, and the clients' questions still waiting for her on Telegram."""
    return await knowledge.overview(session, tenant.id, datetime.now(UTC))


@router.put("/learned/{learned_id}")
async def change_learned(learned_id: UUID, payload: LearnedIn, tenant: Tenant = Depends(current_tenant),
                         session: AsyncSession = Depends(get_session)):
    learned = await learned_of_tenant(session, tenant, learned_id)
    if reason := knowledge.sensitive(payload.answer):
        raise api_error(422, "sensitive", f"No la guardo: tiene {reason}, y el bot se la diría a otros clientes")
    learned.answer = payload.answer.strip()
    await session.commit()
    return await knowledge.overview(session, tenant.id, datetime.now(UTC))


@router.delete("/learned/{learned_id}", status_code=204)
async def remove_learned(learned_id: UUID, tenant: Tenant = Depends(current_tenant),
                         session: AsyncSession = Depends(get_session)):
    """The bot stops using it; the client's question goes to an advisor again."""
    learned = await learned_of_tenant(session, tenant, learned_id)
    learned.status = "retirada"
    await session.commit()
