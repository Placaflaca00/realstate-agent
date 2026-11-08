import json

import httpx
import pytest

from app.api.deps import get_maps
from app.main import app
from app.services.google_maps import Bounds, GoogleMapsClient, MapsError, MapsUnavailable

PY = Bounds(-27.61, -62.65, -19.29, -54.26)


def client_with(handler) -> tuple[GoogleMapsClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(record))
    return GoogleMapsClient("test-key", http=http, search_bounds=PY), seen


async def test_geocode_parses_bounds_and_restricts_to_country():
    result = {"formatted_address": "San Bernardino, Paraguay", "place_id": "sb", "types": ["locality"],
              "geometry": {"location": {"lat": -25.31, "lng": -57.29}, "location_type": "APPROXIMATE",
                           "bounds": {"northeast": {"lat": -25.28, "lng": -57.26}, "southwest": {"lat": -25.34, "lng": -57.31}}}}
    maps, seen = client_with(lambda _: httpx.Response(200, json={"status": "OK", "results": [result]}))

    (match,) = await maps.geocode_address("San Bernardino")

    assert seen[0].url.params["components"] == "country:PY"
    assert seen[0].url.params["key"] == "test-key"
    assert match.bounds == Bounds(-25.34, -57.31, -25.28, -57.26)
    assert match.precision == "APPROXIMATE"


async def test_geocode_zero_results_is_empty_and_denied_is_an_error():
    empty, _ = client_with(lambda _: httpx.Response(200, json={"status": "ZERO_RESULTS", "results": []}))
    denied, _ = client_with(lambda _: httpx.Response(200, json={"status": "REQUEST_DENIED", "error_message": "API not enabled"}))

    assert await empty.geocode_address("nada") == []
    with pytest.raises(MapsError, match="REQUEST_DENIED"):
        await denied.geocode_address("algo")


async def test_find_place_sends_field_mask_and_country_box():
    place = {"id": "lake", "displayName": {"text": "Lago Ypacaraí"}, "formattedAddress": "Paraguay",
             "location": {"latitude": -25.33, "longitude": -57.32},
             "viewport": {"low": {"latitude": -25.42, "longitude": -57.39}, "high": {"latitude": -25.25, "longitude": -57.25}}}
    maps, seen = client_with(lambda _: httpx.Response(200, json={"places": [place]}))

    (match,) = await maps.find_place("lago Ypacaraí", limit=1)

    body = json.loads(seen[0].content)
    assert seen[0].headers["X-Goog-Api-Key"] == "test-key"
    assert "places.viewport" in seen[0].headers["X-Goog-FieldMask"]
    assert body["locationRestriction"]["rectangle"]["low"] == {"latitude": -27.61, "longitude": -62.65}
    assert match.name == "Lago Ypacaraí" and match.bounds.diagonal_m() > 10_000


async def test_find_place_http_error_raises():
    maps, _ = client_with(lambda _: httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED", "message": "billing"}}))
    with pytest.raises(MapsError, match="PERMISSION_DENIED"):
        await maps.find_place("algo")


async def test_missing_key_is_reported_as_503(client):
    with pytest.raises(MapsUnavailable):
        await GoogleMapsClient("").find_place("algo")
    app.dependency_overrides[get_maps] = lambda: GoogleMapsClient("")
    response = await client.post("/api/v1/properties/search", json={"filters": {"near": [{"name": "Lago Ypacaraí"}]}})
    assert response.status_code == 503 and response.json()["error"] == "maps_not_configured"
