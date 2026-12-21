"""Small helpers: convert latitude/longitude to metres and back."""
import math

M_PER_DEG_LAT = 110540.0


def origin(points):
    """Centre of a list of dicts that have lat/lon."""
    return (sum(p["lat"] for p in points) / len(points),
            sum(p["lon"] for p in points) / len(points))


def to_xy(lat, lon, o):
    x = (lon - o[1]) * 111320.0 * math.cos(math.radians(o[0]))
    y = (lat - o[0]) * M_PER_DEG_LAT
    return x, y


def to_latlon(x, y, o):
    lat = o[0] + y / M_PER_DEG_LAT
    lon = o[1] + x / (111320.0 * math.cos(math.radians(o[0])))
    return lat, lon


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])
