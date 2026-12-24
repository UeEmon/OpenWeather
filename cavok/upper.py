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
import urllib.error
import urllib.parse

from . import collector

URL = 'https://api.open-meteo.com/v1/forecast'
LEVELS = [1000, 925, 850, 700, 500, 400, 300, 250, 200]
FIELDS = ('temperature', 'relative_humidity', 'wind_speed', 'wind_direction')
SURFACE = {'wind_speed_10m': 'wind_kt', 'wind_direction_10m': 'wind_dir', 'wind_gusts_10m': 'gust_kt', 'precipitation': 'rain_mm', 'weather_code': 'code', 'visibility': 'visibility_m',
           'cloud_cover_low': 'low', 'cloud_cover_mid': 'mid', 'cloud_cover_high': 'high'}
CACHE_SECONDS, PAUSE = 1800, 1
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
    return ask(url(points, start, end, levels), len(points), get)


def steady(address):
    """One more try when the connection breaks; an answer that refuses is final."""
    try:
        return collector.download(address)
    except urllib.error.HTTPError:
        raise
    except OSError:
        time.sleep(PAUSE)
        return collector.download(address)


def ask(address, count, get=None):
    """The answer for each of the points in the address, kept for half an hour."""
    with _lock:
        for key in [k for k, (kept, _) in _cache.items() if time.time() - kept > CACHE_SECONDS]:
            del _cache[key]
        if address in _cache:
            return _cache[address][1]
    data = json.loads((get or steady)(address))
    data = data if isinstance(data, list) else [data]
    if len(data) != count or not all(isinstance(d, dict) and isinstance(d.get('hourly'), dict) for d in data):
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
    """Vector wind difference per 1,000 ft between neighbouring levels, and their Richardson number: how far the stability holds the shear down."""
    out = []
    for low, high in zip(levels, levels[1:]):
        (u1, v1), (u2, v2) = components(low), components(high)
        apart, thick = math.hypot(u2 - u1, v2 - v1), high['ft'] - low['ft']
        a, b = potential(low), potential(high)
        ri = 9.81 * (b - a) / ((a + b) / 2) * thick * .3048 / max(apart * .5144, .5) ** 2
        out.append({'base_ft': low['ft'], 'top_ft': high['ft'], 'shear_kt': round(apart / (thick / 1000), 1), 'ri': round(max(-9, min(99, ri)), 1)})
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


# the stability of the air, from the same levels

def potential(level):
    """Potential temperature in kelvin."""
    return (level['temp_c'] + 273.15) * (1000 / level['hpa']) ** .2857


def dew_point(temp_c, rh):
    a = math.log(max(rh, 1) / 100) + 17.625 * temp_c / (243.04 + temp_c)
    return 243.04 * a / (17.625 - a)


def lifted(temp_c, dew_c, base, top):
    """The temperature of air lifted from one pressure to another: dry until it is saturated, then with the heat of condensation."""
    t, dew = temp_c + 273.15, dew_c + 273.15
    condensed = 1 / (1 / (dew - 56) + math.log(t / dew) / 800) + 56  # Bolton (1980)
    p = min(base, base * (condensed / t) ** 3.5)
    if p <= top:
        return t * (top / base) ** .2857 - 273.15
    t, steps = condensed, 60
    ratio = (top / p) ** (1 / steps)
    for _ in range(steps):
        c = t - 273.15
        vapour = 6.112 * math.exp(17.67 * c / (c + 243.5))
        mixed = .622 * vapour / (p - vapour)
        t += (287 * t + 2.501e6 * mixed) / (1004 + 2.501e6 ** 2 * mixed * .622 / (287 * t * t)) * math.log(ratio)
        p *= ratio
    return t - 273.15


CLOUD_RH, DRY_RH = 80, 50  # CAVOK's own guides on levels this far apart


def indices(levels):
    """What the profile says about convection, inversions and turbulence under a layer of middle cloud."""
    at, out = {l['hpa']: l for l in levels}, {'showalter': None, 'k_index': None}
    if {850, 700, 500} <= set(at):
        low, mid, high = at[850], at[700], at[500]
        dew = dew_point(low['temp_c'], low['rh'])
        out['showalter'] = round(high['temp_c'] - lifted(low['temp_c'], dew, 850, 500), 1)
        out['k_index'] = round(low['temp_c'] - high['temp_c'] + dew - (mid['temp_c'] - dew_point(mid['temp_c'], mid['rh'])))
    out['inversions'] = [{'base_ft': a['ft'], 'top_ft': b['ft'], 'warmer_c': round(b['temp_c'] - a['temp_c'], 1)} for a, b in zip(levels, levels[1:]) if b['hpa'] >= 700 and b['temp_c'] > a['temp_c']]
    # Thick middle cloud, freezing at its base, over dry air: the falling snow evaporates and the cooled air turns over, whatever the shear.
    out['cloud_base_ft'] = next((b['ft'] for a, b, c in zip(levels, levels[1:], levels[2:])
                                 if 700 >= b['hpa'] >= 500 and min(b['rh'], c['rh']) >= CLOUD_RH and b['temp_c'] <= 0 and a['rh'] <= DRY_RH), None)
    return out
