"""Thin client for Google Geocoding (addresses) and Places Text Search (named places like lakes or malls)."""
from dataclasses import dataclass
from math import asin, cos, radians, sin, sqrt

import httpx

from ..core.config import settings

GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACES_FIELD_MASK = "places.id,places.displayName,places.formattedAddress,places.location,places.viewport,places.types"


class MapsUnavailable(Exception):
    """No API key configured."""


class MapsError(Exception):
    """Google rejected the request (bad key, API not enabled, quota, billing...)."""


@dataclass(frozen=True)
class Bounds:
    south: float
    west: float
    north: float
    east: float

    def diagonal_m(self) -> float:
        return haversine_m(self.south, self.west, self.north, self.east)


@dataclass(frozen=True)
class PlaceMatch:
    name: str
    formatted_address: str
    latitude: float
    longitude: float
    place_id: str
    types: tuple[str, ...] = ()
    bounds: Bounds | None = None
    precision: str | None = None


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    value = sin(radians(lat2 - lat1) / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * asin(sqrt(value))


def parse_bounds(value: str) -> Bounds:
    south, west, north, east = (float(part) for part in value.split(","))
    return Bounds(south, west, north, east)


class GoogleMapsClient:
    def __init__(self, api_key: str, http: httpx.AsyncClient | None = None, region_code: str = "PY",
                 language: str = "es", search_bounds: Bounds | None = None):
        self.api_key, self.region_code, self.language = api_key, region_code, language
        self.search_bounds = search_bounds
        self.http = http or httpx.AsyncClient(timeout=10)

    @classmethod
    def from_settings(cls) -> "GoogleMapsClient":
        return cls(settings.google_maps_api_key, region_code=settings.maps_region_code, language=settings.maps_language,
                   search_bounds=parse_bounds(settings.maps_search_bounds) if settings.maps_search_bounds else None)

    def _require_key(self) -> None:
        if not self.api_key:
            raise MapsUnavailable("GOOGLE_MAPS_API_KEY is not configured")

    async def geocode_address(self, address: str) -> list[PlaceMatch]:
        self._require_key()
        params = {"address": address, "key": self.api_key, "language": self.language, "region": self.region_code.lower(),
                  "components": f"country:{self.region_code}"}
        response = await self.http.get(GEOCODE_URL, params=params)
        body = response.json()
        status = body.get("status")
        if status == "ZERO_RESULTS":
            return []
        if response.status_code != 200 or status != "OK":
            raise MapsError(f"geocoding {status or response.status_code}: {body.get('error_message', '')}".strip())
        return [self._from_geocode(item) for item in body.get("results", [])]

    async def find_place(self, query: str, limit: int = 3) -> list[PlaceMatch]:
        self._require_key()
        payload: dict = {"textQuery": query, "languageCode": self.language, "regionCode": self.region_code, "pageSize": limit}
        if self.search_bounds:
            b = self.search_bounds
            payload["locationRestriction"] = {"rectangle": {"low": {"latitude": b.south, "longitude": b.west},
                                                            "high": {"latitude": b.north, "longitude": b.east}}}
        headers = {"X-Goog-Api-Key": self.api_key, "X-Goog-FieldMask": PLACES_FIELD_MASK}
        response = await self.http.post(PLACES_SEARCH_URL, json=payload, headers=headers)
        body = response.json()
        if response.status_code != 200:
            error = body.get("error", {})
            raise MapsError(f"places {error.get('status', response.status_code)}: {error.get('message', '')}".strip())
        return [self._from_place(item) for item in body.get("places", [])]

    @staticmethod
    def _from_geocode(item: dict) -> PlaceMatch:
        geometry = item["geometry"]
        box = geometry.get("bounds")
        return PlaceMatch(
            name=item["formatted_address"],
            formatted_address=item["formatted_address"],
            latitude=geometry["location"]["lat"],
            longitude=geometry["location"]["lng"],
            place_id=item.get("place_id", ""),
            types=tuple(item.get("types", [])),
            bounds=Bounds(box["southwest"]["lat"], box["southwest"]["lng"], box["northeast"]["lat"], box["northeast"]["lng"]) if box else None,
            precision=geometry.get("location_type"),
        )

    @staticmethod
    def _from_place(item: dict) -> PlaceMatch:
        viewport = item.get("viewport")
        return PlaceMatch(
            name=item.get("displayName", {}).get("text", ""),
            formatted_address=item.get("formattedAddress", ""),
            latitude=item["location"]["latitude"],
            longitude=item["location"]["longitude"],
            place_id=item.get("id", ""),
            types=tuple(item.get("types", [])),
            bounds=Bounds(viewport["low"]["latitude"], viewport["low"]["longitude"],
                          viewport["high"]["latitude"], viewport["high"]["longitude"]) if viewport else None,
        )
