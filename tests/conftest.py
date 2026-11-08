import os

import fakeredis
import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.deps import get_maps, get_session
from app.core.config import settings
from app.main import app
from app.models import Base, Tenant
from app.services.google_maps import PlaceMatch

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://realestate:realestate@localhost:5432/realestate_test"
)


class FakeMaps:
    """Stands in for GoogleMapsClient: answers only the queries registered in `places` / `addresses`."""

    def __init__(self):
        self.places: dict[str, PlaceMatch] = {}
        self.addresses: dict[str, list[PlaceMatch]] = {}
        self.queries: list[str] = []

    async def find_place(self, query: str, limit: int = 3) -> list[PlaceMatch]:
        self.queries.append(query)
        return [self.places[query]] if query in self.places else []

    async def geocode_address(self, address: str) -> list[PlaceMatch]:
        return self.addresses.get(address, [])


@pytest.fixture(autouse=True)
def advisor(monkeypatch):
    """The advisor who signs a new client's first message: the same in every test, whatever the .env says."""
    monkeypatch.setattr(settings, "advisor_name", "María Cecilia Calcena")
    monkeypatch.setattr(settings, "advisor_title", "Real Estate Advisor")
    monkeypatch.setattr(settings, "advisor_short_name", "Cecilia")
    monkeypatch.setattr(settings, "public_website_url", "https://catalogo.test/")


@pytest.fixture
async def engine():
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.begin() as connection:
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS postgis"))
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))  # enabled once by a superuser
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS unaccent"))
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def session(engine):
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        yield db


@pytest.fixture
async def tenant(session):
    tenant = Tenant(slug="demo", name="Demo Inmobiliaria")
    session.add(tenant)
    await session.commit()
    return tenant


@pytest.fixture
def maps():
    return FakeMaps()


@pytest.fixture
async def redis():
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    yield client
    await client.aclose()


@pytest.fixture
async def client(engine, maps, tenant):
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def test_session():
        async with factory() as db:
            yield db

    app.dependency_overrides[get_session] = test_session
    app.dependency_overrides[get_maps] = lambda: maps
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http
    app.dependency_overrides.clear()
