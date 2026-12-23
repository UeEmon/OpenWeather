"""Datasets in the shape the collector stores, and a PNG, for tests without the network."""
import struct
import zlib

from tests.test_taf import RJSK, at, iso


def png(width=8, height=8):
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    rows = b''.join(b'\0' + b'\xff\xff\xff' * width for _ in range(height))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')


def metar(code, lat, lon, visib='6+', raw=None):
    return {'obsTime': at(22, 4), 'rawOb': raw or f'METAR {code} 220400Z 13006KT {"9999" if visib == "6+" else "0800"} FEW030', 'obsTimeIso': iso(22, 4), 'fltCat': 'VFR', 'clouds': [{'cover': 'FEW', 'base': 3000}], 'wdir': 130, 'wspd': 6, 'visib': visib, 'lat': lat, 'lon': lon}


def datasets():
    return {'metar': {'latest': {'RJTT': metar('RJTT', 35.55, 139.78), 'RJSK': metar('RJSK', 39.62, 140.22)}, 'stale': False},
            'taf': {'forecasts': {'RJSK': RJSK}, 'stale': False}, 'sigmet': {'sigmets': []}, 'aireport': {'reports': []}}


PLAN = {'departure': 'RJTT', 'arrival': 'RJSK', 'etd': iso(22, 4, 50), 'eta': iso(22, 6), 'altitude_ft': 24000}


def upper_air(shear_from=20000):
    """An Open-Meteo answer for nine points: 10 kt of wind, and 100 kt more above shear_from."""
    from cavok import upper
    hours = [at(22, h) for h in range(3, 9)]

    def one():
        block = {'time': hours}
        for level, ft in zip(upper.LEVELS, upper.ALTITUDES):
            for field, value in zip(upper.FIELDS, (10 - ft / 1000, 85, 110 if ft > shear_from else 10, 270)):
                block[f'{field}_{level}hPa'] = [value] * len(hours)
        return {'hourly': block}
    return [one() for _ in range(9)]
