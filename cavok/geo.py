"""Great-circle geometry on (lat, lon) pairs in degrees."""
import math

EARTH_KM = 6371.0
KM_PER_NM = 1.852


def distance_km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * EARTH_KM * math.asin(math.sqrt(min(1.0, h)))


def between(a, b, f):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    d = distance_km(a, b) / EARTH_KM
    if d < 1e-9:
        return a
    s1, s2 = math.sin((1 - f) * d) / math.sin(d), math.sin(f * d) / math.sin(d)
    x = s1 * math.cos(la1) * math.cos(lo1) + s2 * math.cos(la2) * math.cos(lo2)
    y = s1 * math.cos(la1) * math.sin(lo1) + s2 * math.cos(la2) * math.sin(lo2)
    z = s1 * math.sin(la1) + s2 * math.sin(la2)
    return math.degrees(math.atan2(z, math.hypot(x, y))), math.degrees(math.atan2(y, x))


def densify(points, step_km=20):
    out = [points[0]]
    for a, b in zip(points, points[1:]):
        n = max(1, math.ceil(distance_km(a, b) / step_km))
        out += [between(a, b, i / n) for i in range(1, n + 1)]
    return out


def along(points, fraction):
    """The point at a fraction (0-1) of the whole route length."""
    legs = [distance_km(a, b) for a, b in zip(points, points[1:])]
    left = fraction * sum(legs)
    for a, b, leg in zip(points, points[1:], legs):
        if left <= leg or b is points[-1]:
            return between(a, b, min(1.0, left / leg) if leg else 0)
        left -= leg


def inside(point, polygon):
    lat, lon = point
    hit = False
    for (a_lat, a_lon), (b_lat, b_lon) in zip(polygon, polygon[1:] + polygon[:1]):
        if (a_lat > lat) != (b_lat > lat) and lon < (b_lon - a_lon) * (lat - a_lat) / (b_lat - a_lat) + a_lon:
            hit = not hit
    return hit


def relation(polygon, route, near_km):
    """How an area lies to a densified route: crosses, near, no_geometry or None."""
    if len(polygon) < 3:
        return 'no_geometry'
    if any(inside(p, polygon) for p in route):
        return 'crosses'
    edge = densify(polygon + polygon[:1], 30)
    return 'near' if min(distance_km(p, q) for p in route[::3] for q in edge) <= near_km else None
