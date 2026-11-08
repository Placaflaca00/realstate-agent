from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import Agent, Lead, Property, Visit


def a_property(tenant, **overrides) -> Property:
    values = {"reference_code": "P-000001", "slug": "casa-villa-morra", "title": "Casa en Villa Morra", "operation": "venta",
              "property_type": "casa", "price": 350_000, "city": "Asunción", "bedrooms": 3}
    return Property(tenant_id=tenant.id, **(values | overrides))


async def seed(session, tenant):
    agent = Agent(tenant_id=tenant.id, name="Ana", email="ana@example.com")
    prop = a_property(tenant)
    lead = Lead(tenant_id=tenant.id, phone="+595981000000", intent="comprar")
    session.add_all([agent, prop, lead])
    await session.flush()
    return agent, prop, lead


async def test_full_graph_persists(session, tenant):
    agent, prop, lead = await seed(session, tenant)
    start = datetime.now(UTC) + timedelta(days=1)
    session.add(Visit(tenant_id=tenant.id, property_id=prop.id, lead_id=lead.id, agent_id=agent.id,
                      starts_at=start, ends_at=start + timedelta(minutes=45)))
    await session.commit()


async def test_rejects_unknown_property_status(session, tenant):
    session.add(a_property(tenant, status="volando"))
    with pytest.raises(IntegrityError):
        await session.commit()


async def test_agent_cannot_be_double_booked(session, tenant):
    agent, prop, lead = await seed(session, tenant)
    start = datetime.now(UTC) + timedelta(days=1)
    for _ in range(2):
        session.add(Visit(tenant_id=tenant.id, property_id=prop.id, lead_id=lead.id, agent_id=agent.id,
                          starts_at=start, ends_at=start + timedelta(minutes=45)))
    with pytest.raises(IntegrityError):
        await session.commit()


async def test_latitude_without_longitude_is_rejected(session, tenant):
    session.add(a_property(tenant, latitude=-25.3))
    with pytest.raises(IntegrityError):
        await session.commit()


async def test_location_is_derived_from_coordinates(session, tenant):
    prop = a_property(tenant, latitude=-25.2867, longitude=-57.3333)
    session.add(prop)
    await session.commit()
    await session.refresh(prop)
    assert prop.location is not None
