"""Web-Mercator maps drawn as SVG and turned into PNG by ffmpeg (librsvg). No browser."""
import base64
import math
import subprocess
from xml.sax.saxutils import escape

from . import geo, places

GSI = 'https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png'
FONT = "'Noto Sans CJK JP','Noto Sans JP','IPAexGothic','IPAGothic','Hiragino Sans'"  # Japanese glyphs only: no generic fallback, which may be a Chinese font
NOWCAST = 'jmatile/data/nowc/'
JAPAN = (20.0, 122.0, 46.0, 154.0)  # where the tiles exist (south, west, north, east)


def x_of(lon, z):
    return (lon + 180) / 360 * 256 * 2 ** z


def y_of(lat, z):
    s = math.sin(math.radians(max(-85, min(85, lat))))
    return (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * 256 * 2 ** z


def bounds(points, pad, min_span):
    lats, lons = [p[0] for p in points], [p[1] for p in points]
    c_lat, c_lon = (min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2
    d_lat, d_lon = (max(min_span, (max(v) - min(v)) * (1 + pad)) for v in (lats, lons))
    return c_lat - d_lat / 2, c_lon - d_lon / 2, c_lat + d_lat / 2, c_lon + d_lon / 2


class View:
    """Fit a lat/lon box into a frame at the largest whole zoom that holds it."""

    def __init__(self, box, width, height, zooms=(2, 10)):
        south, west, north, east = box
        z = zooms[1]
        while z > zooms[0] and (x_of(east, z) - x_of(west, z) > width or y_of(south, z) - y_of(north, z) > height):
            z -= 1
        self.z, self.w, self.h = z, width, height
        self.ox = (x_of(west, z) + x_of(east, z)) / 2 - width / 2
        self.oy = (y_of(south, z) + y_of(north, z)) / 2 - height / 2

    def xy(self, lat, lon):
        return x_of(lon, self.z) - self.ox, y_of(lat, self.z) - self.oy

    def lat_lon(self, px, py):
        n = 256 * 2 ** self.z
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (py + self.oy) / n)))), (px + self.ox) / n * 360 - 180


def tiles(view, mime, template, get):
    # JMA's nowcast has tiles at even zooms only: at an odd one the server answers with an empty picture, which looks like no rain at all.
    z = view.z + view.z % 2 if NOWCAST in template else view.z
    out, n, size = [], 2 ** z, 256 * 2 ** (view.z - z)
    for ty in range(max(0, int(view.oy // size)), min(n - 1, int((view.oy + view.h) // size)) + 1):
        for tx in range(int(view.ox // size), int((view.ox + view.w) // size) + 1):
            px, py = tx * size - view.ox, ty * size - view.oy
            south, west = view.lat_lon(px, py + size)
            north, east = view.lat_lon(px + size, py)
            if east < JAPAN[1] or west > JAPAN[3] or north < JAPAN[0] or south > JAPAN[2]:
                continue
            try:
                raw = get(template.format(z=z, x=tx % n, y=ty))
            except OSError:
                continue
            out.append(f'<image x="{px:.1f}" y="{py:.1f}" width="{size + .5}" height="{size + .5}" href="data:{mime};base64,{base64.b64encode(raw).decode()}"/>')
    return ''.join(out)


def graticule(view, dark):
    south, west = view.lat_lon(0, view.h)
    north, east = view.lat_lon(view.w, 0)
    span = max(east - west, north - south)
    step = next((s for s in (0.25, 0.5, 1, 2, 5, 10, 20) if span / s <= 8), 30)
    ink, out = '#dbe7ee' if dark else '#3b5f72', []
    lon = math.ceil(west / step) * step
    while lon <= east:
        x, _ = view.xy(0, lon)
        out.append(f'<line x1="{x:.1f}" y1="0" x2="{x:.1f}" y2="{view.h}"/><text x="{x + 4:.1f}" y="{view.h - 8}" stroke="none">{lon:g}°E</text>')
        lon += step
    lat = math.ceil(south / step) * step
    while lat <= north:
        _, y = view.xy(lat, 0)
        out.append(f'<line x1="0" y1="{y:.1f}" x2="{view.w}" y2="{y:.1f}"/><text x="6" y="{y - 4:.1f}" stroke="none">{lat:g}°N</text>')
        lat += step
    return f'<g stroke="{ink}" stroke-width=".7" stroke-dasharray="3 5" fill="{ink}" font-size="13">' + ''.join(out) + '</g>'


def tag(x, y, text, size):
    w = sum(1.0 if ord(c) >= 0x2E80 else 0.62 for c in text) * size + 12
    return (f'<rect x="{x - w / 2:.1f}" y="{y - size - 3:.1f}" width="{w:.1f}" height="{size + 8}" rx="3" fill="#0d2233"/>'
            f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="middle" font-weight="bold" fill="#fff">{escape(text)}</text>')


def overlay(view, bundle, focus=None, size=17):
    """SIGMET areas, route, waypoints and airports."""
    out = []
    for f in bundle['facts']:
        if f['type'] == 'SIGMET' and len(f.get('coords') or []) >= 3:
            pts = ' '.join('%.1f,%.1f' % view.xy(*p) for p in f['coords'])
            strong = f['id'] == focus
            out.append(f'<polygon points="{pts}" fill="#d7263d" fill-opacity="{0.35 if strong else 0.15}" stroke="#d7263d" stroke-width="{3 if strong else 2}"/>')
    back = bundle.get('back')
    if back:  # under the way out, and in another colour
        line = ' '.join('%.1f,%.1f' % view.xy(*p) for p in back['route'])
        out.append(f'<polyline points="{line}" fill="none" stroke="#0d2233" stroke-width="15" stroke-opacity=".7"/><polyline points="{line}" fill="none" stroke="#7fd0ff" stroke-width="12"/>')
    line = ' '.join('%.1f,%.1f' % view.xy(*p) for p in bundle['route'])
    out.append(f'<polyline points="{line}" fill="none" stroke="#0d2233" stroke-width="8" stroke-opacity=".7"/><polyline points="{line}" fill="none" stroke="#ffb000" stroke-width="4"/>')
    points, returning = bundle['request']['waypoints'], (bundle['request'].get('return') or {'waypoints': []})['waypoints']
    told = {(a['lat'], a['lon']) for a in bundle['airports'].values()}  # drawn below as places
    for w, following in zip([*points, *returning], [*points[1:], None, *returning[1:], None]):
        if (w['lat'], w['lon']) in told:
            continue
        told.add((w['lat'], w['lon']))
        x, y = view.xy(w['lat'], w['lon'])
        if 'hold_min' not in w and w.get('via') and following and following.get('via') == w['via']:  # only passed on the same airway: a small dot without a name
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="#ffb000" stroke="#0d2233" stroke-width="1"/>')
            continue
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="#ffb000" stroke="#0d2233" stroke-width="2"/>' + tag(x, y - 13, w['name'], size - 4))
    for role, a in bundle['airports'].items():
        if (a['lat'], a['lon']) not in told:  # the way back ends where the flight began
            continue
        told.discard((a['lat'], a['lon']))
        x, y = view.xy(a['lat'], a['lon'])
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="8" fill="{"#ccd6dd" if role == "alternate" else "#fff"}" stroke="#0d2233" stroke-width="3"/>' + tag(x, y - 16, places.label(a['icao'], a['name']), size))
    return ''.join(out)


def offered(view, lines, size=17):
    """Other routes, each with a letter where it is farthest from the planned one and from the other letters."""
    out, placed, tags = [], [], []
    for letter, points, plan in lines:
        path = ' '.join('%.1f,%.1f' % view.xy(*p) for p in points)
        out.append(f'<polyline points="{path}" fill="none" stroke="#fff" stroke-width="7" stroke-opacity=".8"/><polyline points="{path}" fill="none" stroke="#0a7d6c" stroke-width="4" stroke-dasharray="12 7"/>')
        placed.append(max(points, key=lambda p: min(geo.distance_km(p, q) for q in [*plan, *placed])))
        x, y = view.xy(*placed[-1])
        tags.append(tag(x, y + size / 2, letter, size))
    return ''.join(out + tags)


def warned(view, items, size=15):
    """Areas of navigational warnings, each with its kind."""
    out, tags, taken = [], [], []
    for w in items:
        for area in w['areas']:
            xy = [view.xy(*p) for p in area['points']]
            if len(xy) == 1:
                out.append(f'<circle cx="{xy[0][0]:.1f}" cy="{xy[0][1]:.1f}" r="9" fill="#7a3fb0" fill-opacity=".5" stroke="#7a3fb0" stroke-width="2"/>')
            else:
                shape, fill = ('polygon', '#7a3fb0') if area['shape'] == 'area' else ('polyline', 'none')
                out.append(f'<{shape} points="{" ".join("%.1f,%.1f" % p for p in xy)}" fill="{fill}" fill-opacity=".16" stroke="#7a3fb0" stroke-width="2.5" stroke-dasharray="9 5"/>')
            x, y = (sum(v) / len(xy) for v in zip(*xy))
            if 40 < x < view.w - 40 and 30 < y < view.h - 30 and all(abs(x - a) > 90 or abs(y - b) > size + 10 for a, b in taken):
                taken.append((x, y))
                tags.append(tag(x, y + size / 2, w['what'], size))
    return ''.join(out + tags)


def route_map(bundle, width, height, layers, get, zooms, dark=False, box=None, focus=None, offers=(), warnings=()):
    """(svg, templates of the layers that had at least one tile)."""
    ends = [(a['lat'], a['lon']) for a in bundle['airports'].values()]
    view = View(box or bounds(bundle['route'] + (bundle.get('back') or {'route': []})['route'] + ends + [p for _, points, _ in offers for p in points], 0.5, 4), width, height, zooms)
    drawn, used = [], []
    for mime, template in layers:
        part = tiles(view, mime, template, get)
        if part:
            used.append(template)
            drawn.append(part)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="{FONT}" xml:lang="ja">'
            f'<rect width="{width}" height="{height}" fill="{"#17252e" if dark else "#d6e4ea"}"/>' + ''.join(drawn) + graticule(view, dark)
            + warned(view, warnings) + offered(view, offers) + overlay(view, bundle, focus) + '</svg>'), used


def to_png(svg, path):
    source = path.with_suffix('.svg')
    source.write_text(svg, encoding='utf-8')
    try:
        done = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-threads', '1', '-i', str(source), '-frames:v', '1', str(path)], capture_output=True, timeout=120)
        if done.returncode:
            raise ValueError('SVGの変換に失敗しました: ' + done.stderr.decode(errors='replace')[-200:])
    finally:
        source.unlink()
