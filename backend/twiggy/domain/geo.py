"""Cities, distances and the delivery-time model."""

import math

# City centre, plus a few localities so an address changes the ETA. Approximate coordinates.
CITIES: dict[str, dict[str, tuple[float, float]]] = {
    "Bengaluru": {
        "City centre": (12.9716, 77.5946),
        "Indiranagar": (12.9719, 77.6412),
        "Koramangala": (12.9352, 77.6245),
        "Jayanagar": (12.9299, 77.5826),
        "Malleshwaram": (13.0035, 77.5709),
    },
    "Mumbai": {
        "City centre": (19.0760, 72.8777),
        "Bandra West": (19.0596, 72.8295),
        "Andheri East": (19.1155, 72.8727),
        "Powai": (19.1176, 72.9060),
        "Dadar": (19.0178, 72.8478),
    },
    "Delhi": {
        "City centre": (28.6139, 77.2090),
        "Connaught Place": (28.6315, 77.2167),
        "Hauz Khas": (28.5494, 77.2001),
        "Karol Bagh": (28.6519, 77.1909),
        "Lajpat Nagar": (28.5677, 77.2433),
    },
    "Hyderabad": {
        "City centre": (17.3850, 78.4867),
        "Banjara Hills": (17.4156, 78.4347),
        "Begumpet": (17.4447, 78.4664),
        "Charminar": (17.3616, 78.4747),
        "Secunderabad": (17.4399, 78.4983),
    },
    "Chennai": {
        "City centre": (13.0827, 80.2707),
        "T Nagar": (13.0418, 80.2341),
        "Adyar": (13.0012, 80.2565),
        "Anna Nagar": (13.0850, 80.2101),
        "Mylapore": (13.0368, 80.2676),
    },
    "Pune": {
        "City centre": (18.5204, 73.8567),
        "Koregaon Park": (18.5362, 73.8940),
        "Shivajinagar": (18.5308, 73.8475),
        "Kothrud": (18.5074, 73.8077),
        "Viman Nagar": (18.5679, 73.9143),
    },
}
_CITY_ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi"}
_CITY_ALIASES |= {"madras": "Chennai", "poona": "Pune"}

ROAD_FACTOR = 1.3  # road distance over straight-line distance
AVERAGE_KMPH = 25


def resolve_city(name: str) -> str | None:
    key = name.strip().lower()
    if key in _CITY_ALIASES:
        return _CITY_ALIASES[key]
    return next((city for city in CITIES if city.lower() == key), None)


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle (haversine) distance."""
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    )
    return 2 * 6371 * math.asin(math.sqrt(h))


def travel_minutes(km: float) -> int:
    return math.ceil(km * ROAD_FACTOR / AVERAGE_KMPH * 60)
