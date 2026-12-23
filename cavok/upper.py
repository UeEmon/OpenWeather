"""Upper wind, temperature and humidity along the route, from Open-Meteo's pressure-level forecast.

Model values on a few pressure levels, not observations. Altitudes are treated
as pressure altitude (standard atmosphere). The levels are 2,000-8,000 ft apart,
so thin shear layers are smoothed out and the real shear can be stronger.
"""
import datetime as dt
import json
import math
import threading
import time
import urllib.parse

from . import collector

URL = 'https://api.open-meteo.com/v1/forecast'
LEVELS = [1000, 925, 850, 700, 500, 400, 300, 250, 200]
FIELDS = ('temperature', 'relative_humidity', 'wind_speed', 'wind_direction')
SURFACE = {'wind_speed_10m': 'wind_kt', 'wind_direction_10m': 'wind_dir', 'wind_gusts_10m': 'gust_kt', 'precipitation': 'rain_mm', 'weather_code': 'code', 'visibility': 'visibility_m',
           'cloud_cover_low': 'low', 'cloud_cover_mid': 'mid', 'cloud_cover_high': 'high'}
CACHE_SECONDS = 1800
_cache, _lock = {}, threading.Lock()


def pressure_altitude_ft(hpa):
    if hpa >= 226.32:
        return 145366.45 * (1 - (hpa / 1013.25) ** 0.190284)
    return 36089.24 + 20805.8 * math.log(226.32 / hpa)


ALTITUDES = [round(pressure_altitude_ft(p)) for p in LEVELS]


def url(points, start, end, levels=LEVELS):
    """start and end are whole UTC hours; one request covers every point."""
    hour = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M')
    return URL + '?' + urllib.parse.urlencode({
        'latitude': ','.join(f'{p[0]:.2f}' for p in points), 'longitude': ','.join(f'{p[1]:.2f}' for p in points),
        'hourly': ','.join(f'{f}_{p}hPa' for p in levels for f in FIELDS), 'wind_speed_unit': 'kn', 'timeformat': 'unixtime',
        'timezone': 'GMT', 'start_hour': hour(start), 'end_hour': hour(end)}, safe=',:')


def fetch(points, start, end, get=None, levels=LEVELS):
    address = url(points, start, end, levels)
    with _lock:
        for key in [k for k, (kept, _) in _cache.items() if time.time() - kept > CACHE_SECONDS]:
            del _cache[key]
        if address in _cache:
            return _cache[address][1]
    data = json.loads((get or collector.download)(address))
    data = data if isinstance(data, list) else [data]
    if len(data) != len(points) or not all(isinstance(d, dict) and isinstance(d.get('hourly'), dict) for d in data):
        raise ValueError('unexpected Open-Meteo response shape')
    with _lock:
        if len(_cache) > 64:
            _cache.clear()
        _cache[address] = (time.time(), data)
    return data


def surface(place, start, end, get=None):
    """Hourly model values at the surface of one point for the time of a stay; a value the model does not have is None."""
    hour = lambda t: dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M')
    address = URL + '?' + urllib.parse.urlencode({
        'latitude': f"{place['lat']:.2f}", 'longitude': f"{place['lon']:.2f}", 'hourly': ','.join(SURFACE), 'wind_speed_unit': 'kn', 'timeformat': 'unixtime',
        'timezone': 'GMT', 'start_hour': hour(start // 3600 * 3600), 'end_hour': hour(-(-end // 3600) * 3600)}, safe=',:')
    hourly = json.loads((get or collector.download)(address))['hourly']
    number = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return [{'time': t, **{name: number((hourly.get(field) or [None] * (i + 1))[i]) for field, name in SURFACE.items()}} for i, t in enumerate(hourly['time'])]


def column(hourly, when):
    """The levels that have every value at the forecast hour nearest to when."""
    times = hourly.get('time') or []
    if not times:
        return []
    i = min(range(len(times)), key=lambda n: abs(times[n] - when))
    if abs(times[i] - when) > 5400:
        return []
    out = []
    for level, altitude in zip(LEVELS, ALTITUDES):
        values = [(hourly.get(f'{f}_{level}hPa') or [None] * len(times))[i] for f in FIELDS]
        if all(isinstance(v, (int, float)) for v in values):
            t, rh, speed, direction = values
            out.append({'hpa': level, 'ft': altitude, 'temp_c': t, 'rh': rh, 'wind_kt': speed, 'wind_dir': direction})
    return out


def components(level):
    a = math.radians(level['wind_dir'])
    return -level['wind_kt'] * math.sin(a), -level['wind_kt'] * math.cos(a)


def layers(levels):
    """Vector wind difference per 1,000 ft between neighbouring levels."""
    out = []
    for low, high in zip(levels, levels[1:]):
        (u1, v1), (u2, v2) = components(low), components(high)
        out.append({'base_ft': low['ft'], 'top_ft': high['ft'],
                    'shear_kt': round(math.hypot(u2 - u1, v2 - v1) / ((high['ft'] - low['ft']) / 1000), 1)})
    return out


def at_altitude(levels, ft):
    """Linear interpolation in pressure altitude; None outside the levels rather than an extrapolation."""
    for low, high in zip(levels, levels[1:]):
        if low['ft'] <= ft <= high['ft']:
            f = (ft - low['ft']) / (high['ft'] - low['ft'])
            mix = lambda a, b: a + (b - a) * f
            (u1, v1), (u2, v2) = components(low), components(high)
            u, v = mix(u1, u2), mix(v1, v2)
            return {'temp_c': round(mix(low['temp_c'], high['temp_c'])), 'rh': round(mix(low['rh'], high['rh'])),
                    'wind_kt': round(math.hypot(u, v)), 'wind_dir': round(math.degrees(math.atan2(-u, -v))) % 360 or 360}
    return None


def freezing_ft(levels):
    """Lowest altitude where the temperature falls through 0 °C; None when it never does within the levels."""
    for low, high in zip(levels, levels[1:]):
        if low['temp_c'] > 0 >= high['temp_c']:
            return round(low['ft'] + (high['ft'] - low['ft']) * low['temp_c'] / (low['temp_c'] - high['temp_c']))
    return None
