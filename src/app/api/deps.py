import hmac
from collections.abc import AsyncIterator

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..core.db import SessionLocal
from ..models import Tenant
from ..services.google_maps import GoogleMapsClient


def api_error(status: int, code: str, message: str, **details) -> HTTPException:
    return HTTPException(status, {"error": code, "message": message, "details": details})


async def require_panel_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    if not settings.panel_api_key:
        if settings.app_env == "production":
            raise api_error(503, "panel_not_configured", "PANEL_API_KEY no configurada")
        return
    if not x_api_key or not hmac.compare_digest(x_api_key, settings.panel_api_key):
        raise api_error(401, "unauthorized", "API key inválida")


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


async def current_tenant(session: AsyncSession = Depends(get_session)) -> Tenant:
    tenant = await session.scalar(select(Tenant).where(Tenant.slug == settings.default_tenant_slug))
    if tenant is None:
        raise api_error(503, "tenant_not_configured", f"No existe el tenant '{settings.default_tenant_slug}'")
    return tenant


_maps_client: GoogleMapsClient | None = None


def get_maps() -> GoogleMapsClient:
    global _maps_client
    if _maps_client is None:
        _maps_client = GoogleMapsClient.from_settings()
    return _maps_client
