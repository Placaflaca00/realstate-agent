from app.models import Lead, Property, PropertyInterest
from app.services.google_maps import Bounds, PlaceMatch

# A fake "Lago Ypacaraí": a ~19 km x 14 km box east of Asunción.
LAKE = PlaceMatch(name="Lago Ypacaraí", formatted_address="Lago Ypacaraí, Paraguay", latitude=-25.33, longitude=-57.32,
                  place_id="lake", bounds=Bounds(south=-25.42, west=-57.39, north=-25.25, east=-57.25))
# A mall: small viewport, so distances are measured to its center point.
MALL = PlaceMatch(name="Shopping del Sol", formatted_address="Av. Aviadores del Chaco, Asunción", latitude=-25.2877,
                  longitude=-57.5767, place_id="mall", bounds=Bounds(-25.2887, -57.5777, -25.2867, -57.5757))


async def add_properties(session, tenant, *specs):
    rows = []
    for index, (title, lat, lng, extra) in enumerate(specs):
        row = Property(tenant_id=tenant.id, reference_code=f"P-{index:06d}", slug=f"p-{index}", title=title, operation="venta",
                       property_type="casa", price=200_000, city=extra.pop("city", "San Bernardino"), status=extra.pop("status", "disponible"),
                       latitude=lat, longitude=lng, **extra)
        rows.append(row)
    session.add_all(rows)
    await session.commit()
    return rows


async def search(client, **filters):
    response = await client.post("/api/v1/properties/search", json={"filters": filters})
    assert response.status_code == 200, response.text
    return response.json()


async def test_near_lake_measures_to_the_shore_not_the_center(client, session, tenant, maps):
    maps.places["lago Ypacaraí"] = LAKE
    await add_properties(session, tenant,
                         ("Casa en la costa", -25.31, -57.24, {}),      # ~1 km east of the lake box
                         ("Casa en la isla", -25.35, -57.30, {}),       # inside the box
                         ("Casa en Asunción", -25.29, -57.58, {"city": "Asunción"}),
                         ("Casa sin mapa", None, None, {}),
                         ("Casa reservada", -25.30, -57.245, {"status": "reservada"}))

    body = await search(client, near=[{"name": "Ypacaraí", "kind": "lago", "max_distance_m": 2000}])

    assert maps.queries == ["lago Ypacaraí"]
    assert body["places"][0]["measured_as"] == "area"
    assert [r["title"] for r in body["results"]] == ["Casa en la isla", "Casa en la costa"]
    assert body["results"][0]["distances_m"] == [0]
    assert 900 < body["results"][1]["distances_m"][0] < 1100


async def test_near_small_place_uses_its_point(client, session, tenant, maps):
    maps.places["Shopping del Sol"] = MALL
    await add_properties(session, tenant, ("Depto cerca del shopping", -25.29, -57.58, {"city": "Asunción"}),
                         ("Casa lejos", -25.35, -57.30, {}))

    body = await search(client, near=[{"name": "Shopping del Sol", "kind": "shopping", "max_distance_m": 1000}])

    assert body["places"][0]["measured_as"] == "point"
    assert [r["title"] for r in body["results"]] == ["Depto cerca del shopping"]
    assert 350 < body["results"][0]["distances_m"][0] < 500


async def test_generic_place_is_reported_instead_of_ignored(client, session, tenant, maps):
    await add_properties(session, tenant, ("Casa", -25.31, -57.24, {}))

    body = await search(client, near=[{"kind": "lago"}])

    assert body["results"] == []
    assert body["unresolved"] == [{"name": None, "kind": "lago", "reason": "generic_place_not_supported"}]
    assert maps.queries == []


async def test_unknown_place_is_reported(client, maps):
    body = await search(client, near=[{"name": "Lago Inventado", "kind": "lago"}])
    assert body["unresolved"][0]["reason"] == "not_found"


async def test_city_filter_ignores_accents_and_case(client, session, tenant):
    await add_properties(session, tenant, ("En Asunción", None, None, {"city": "Asunción"}), ("En Luque", None, None, {"city": "Luque"}))
    body = await search(client, cities=["asuncion"])
    assert [r["title"] for r in body["results"]] == ["En Asunción"]


async def test_discarded_properties_are_not_suggested_again(client, session, tenant):
    _kept, discarded = await add_properties(session, tenant, ("Sigue", None, None, {}), ("Descartada", None, None, {}))
    lead = Lead(tenant_id=tenant.id, phone="+595981111111")
    session.add(lead)
    await session.flush()
    session.add(PropertyInterest(lead_id=lead.id, property_id=discarded.id, status="descartada"))
    await session.commit()

    response = await client.post("/api/v1/properties/search", json={"filters": {}, "lead_id": str(lead.id)})

    assert [r["title"] for r in response.json()["results"]] == ["Sigue"]


async def test_agent_sets_pin_location_with_version_check(client, session, tenant, maps):
    maps.places["Lago Ypacaraí"] = LAKE
    (prop,) = await add_properties(session, tenant, ("Casa sin mapa", None, None, {}))
    url = f"/api/v1/admin/properties/{prop.id}/location"

    ok = await client.put(url, json={"latitude": -25.31, "longitude": -57.24, "version": 1})
    stale = await client.put(url, json={"latitude": -25.0, "longitude": -57.0, "version": 1})
    invalid = await client.put(url, json={"latitude": -125.0, "longitude": -57.0, "version": 2})

    assert ok.status_code == 200 and ok.json()["version"] == 2 and ok.json()["location_source"] == "pin"
    assert stale.status_code == 409 and stale.json()["error"] == "version_conflict"
    assert invalid.status_code == 422
    body = await search(client, near=[{"name": "Lago Ypacaraí", "kind": "lago"}])
    assert [r["title"] for r in body["results"]] == ["Casa sin mapa"]


async def test_geocode_returns_candidates_for_the_panel_map(client, maps):
    maps.addresses["Mcal. López 1234, Asunción"] = [PlaceMatch("Mcal. López 1234", "Mcal. López 1234, Asunción, Paraguay",
                                                               -25.29, -57.60, "addr", precision="ROOFTOP")]
    response = await client.get("/api/v1/admin/geocode", params={"q": "Mcal. López 1234, Asunción"})
    assert response.json() == [{"formatted_address": "Mcal. López 1234, Asunción, Paraguay", "latitude": -25.29,
                                "longitude": -57.60, "precision": "ROOFTOP", "place_id": "addr"}]


async def test_admin_endpoints_require_the_panel_key(client, monkeypatch):
    monkeypatch.setattr("app.api.deps.settings.panel_api_key", "secret")
    denied = await client.post("/api/v1/properties/search", json={"filters": {}})
    allowed = await client.post("/api/v1/properties/search", json={"filters": {}}, headers={"X-API-Key": "secret"})
    assert denied.status_code == 401
    assert allowed.status_code == 200
