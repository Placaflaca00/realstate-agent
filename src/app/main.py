from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from .api.v1 import admin, locations, public, search
from .core.db import SessionLocal
from .services.google_maps import MapsError, MapsUnavailable

app = FastAPI(title="Real Estate Agent Backend", version="0.1.0")
app.include_router(admin.router)
app.include_router(locations.router)
app.include_router(search.router)
app.include_router(public.router)


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException):
    body = exc.detail if isinstance(exc.detail, dict) else {"error": "http_error", "message": str(exc.detail), "details": {}}
    return JSONResponse(status_code=exc.status_code, content=body)


@app.exception_handler(MapsUnavailable)
async def maps_unavailable(_: Request, exc: MapsUnavailable):
    return JSONResponse(status_code=503, content={"error": "maps_not_configured", "message": "Google Maps no está configurado", "details": {}})


@app.exception_handler(MapsError)
async def maps_error(_: Request, exc: MapsError):
    return JSONResponse(status_code=502, content={"error": "maps_error", "message": "Google Maps rechazó la solicitud", "details": {"reason": str(exc)}})


@app.get("/health/live")
async def live():
    return {"status": "ok"}


@app.get("/health/ready")
async def ready():
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
        return {"status": "ok", "dependencies": {"postgres": "ok"}}
    except Exception:  # noqa: BLE001 - readiness must report, not raise
        return {"status": "degraded", "dependencies": {"postgres": "error"}}


@app.get("/", include_in_schema=False)
async def panel():
    """The public website is the catalog, a separate site (../realestate-catalog): this server's root is the panel."""
    return RedirectResponse("/admin/")


# Mounted last so every API route above takes precedence over the website files.
app.mount("/", StaticFiles(directory=Path(__file__).parent / "web", html=True), name="web")
