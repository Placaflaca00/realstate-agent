"""Approximate, stable public location so a listing can be shown on a map without revealing the house."""
import random
from math import cos, radians, sin, sqrt

from ..core.language import pick
from ..models import Property

DEFAULT_RADIUS_M = 600
EARTH_M_PER_DEGREE = 111_320


def approximate_point(latitude: float, longitude: float, radius_m: int, rng: random.Random) -> tuple[float, float]:
    # Shift up to 60% of the radius so the circle drawn around the public point always contains the real one.
    distance = radius_m * 0.6 * sqrt(rng.random())
    bearing = rng.uniform(0, 360)
    d_lat = distance * cos(radians(bearing)) / EARTH_M_PER_DEGREE
    d_lng = distance * sin(radians(bearing)) / (EARTH_M_PER_DEGREE * cos(radians(latitude)))
    return round(latitude + d_lat, 6), round(longitude + d_lng, 6)


def refresh_public_location(prop: Property, rng: random.Random | None = None) -> None:
    """Call whenever the exact pin changes. The shift is stored, never recomputed per request: averaging
    many differently-shifted points would reveal the real location."""
    if prop.latitude is None or prop.longitude is None:
        prop.public_latitude = prop.public_longitude = None
        return
    radius = prop.public_radius_m or DEFAULT_RADIUS_M
    prop.public_radius_m = radius
    prop.public_latitude, prop.public_longitude = approximate_point(prop.latitude, prop.longitude, radius, rng or random.SystemRandom())


def rounded_distance(meters: int) -> str:
    """Distances shown to clients are coarse on purpose: exact meters to two or three landmarks would let anyone
    triangulate the property."""
    if meters < 300:
        return pick("a menos de 300 m", "a menos de 300 m")
    if meters < 700:
        return pick("a unos 500 m", "a uns 500 m")
    if meters < 1500:
        return pick("a aproximadamente 1 km", "a aproximadamente 1 km")
    if meters < 10_000:
        return pick("a unos {km} km", "a uns {km} km").format(km=round(meters / 1000))
    return pick("a unos {km} km", "a uns {km} km").format(km=round(meters / 5000) * 5)
