"""Briefing slides drawn as SVG by code, turned into MP4 by ffmpeg (librsvg).

No browser and no GPU: each scene is one still slide with a 2D Web-Mercator
map (GSI pale tiles when reachable, otherwise a plain sea background with a
graticule), the route, airports, SIGMET areas and the sea area, plus the
provider's raw text, the narration caption, the disclaimer and the credits.
"""
import base64
import math
import subprocess
import urllib.request
from xml.sax.saxutils import escape

W, H = 1280, 720
MAP = (20, 66, 780, 500)          # x, y, width, height
PANEL = (815, 66, 445, 500)
FONT = "'Noto Sans CJK JP','Noto Sans JP','IPAexGothic','WenQuanYi Zen Hei',sans-serif"
MONO = "'Noto Sans Mono CJK JP','DejaVu Sans Mono',monospace"
TILE_URL = 'https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png'
JAPAN = (20.0, 122.0, 46.0, 154.0)   # where GSI pale tiles exist (south, west, north, east)
MIN_Z, MAX_Z = 5, 10
SIGMET_COLOR = '#e5484d'


def x_of(lon, z):
    return (lon + 180) / 360 * 256 * 2 ** z


def y_of(lat, z):
    s = math.sin(math.radians(max(-85, min(85, lat))))
    return (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * 256 * 2 ** z


def bounds(points, pad, min_span):
    lats, lons = [p[0] for p in points], [p[1] for p in points]
    c_lat, c_lon = (min(lats) + max(lats)) / 2, (min(lons) + max(lons)) / 2
    d_lat = max(min_span, (max(lats) - min(lats)) * (1 + pad))
    d_lon = max(min_span, (max(lons) - min(lons)) * (1 + pad))
    return c_lat - d_lat / 2, c_lon - d_lon / 2, c_lat + d_lat / 2, c_lon + d_lon / 2


def focus_bounds(timeline, focus):
    if focus in ('airport:departure', 'airport:arrival'):
        a = timeline['airports'][focus.split(':')[1]]
        return bounds([(a['lat'], a['lon'])], 0, 1.2)
    if focus == 'sea' and timeline.get('sea'):
        return bounds([(timeline['sea']['lat'], timeline['sea']['lon'])], 0, 2.4)
    for s in timeline['sigmets']:
        if s['id'] == focus and s['coords']:
            return bounds(s['coords'] + timeline['corners'], 0.15, 1.5)
    return bounds(timeline['route'], 0.3, 1.5)


class View:
    """Fit a lat/lon box into the map frame at the largest zoom that holds it."""

    def __init__(self, box):
        south, west, north, east = box
        mw, mh = MAP[2], MAP[3]
        z = MAX_Z
        while z > 2 and (x_of(east, z) - x_of(west, z) > mw or y_of(south, z) - y_of(north, z) > mh):
            z -= 1
        self.z = z
        cx, cy = (x_of(west, z) + x_of(east, z)) / 2, (y_of(south, z) + y_of(north, z)) / 2
        self.ox, self.oy = cx - mw / 2, cy - mh / 2

    def xy(self, lat, lon):
        return MAP[0] + x_of(lon, self.z) - self.ox, MAP[1] + y_of(lat, self.z) - self.oy

    def lat_lon(self, px, py):
        n = 256 * 2 ** self.z
        lon = (px - MAP[0] + self.ox) / n * 360 - 180
        merc = math.pi * (1 - 2 * (py - MAP[1] + self.oy) / n)
        return math.degrees(math.atan(math.sinh(merc))), lon


def fetch_tile(z, x, y, cache, fetch=None):
    key = (z, x, y)
    if key not in cache:
        try:
            if fetch:
                cache[key] = fetch(z, x, y)
            else:
                req = urllib.request.Request(TILE_URL.format(z=z, x=x, y=y), headers={'User-Agent': 'Umibiyori-Briefing/1.0'})
                with urllib.request.urlopen(req, timeout=8) as r:
                    data = r.read(512 * 1024)
                cache[key] = data if data.startswith(b'\x89PNG') else None
        except OSError:
            cache[key] = None
    return cache[key]


def tiles_svg(view, cache, use_tiles, fetch=None):
    """Background tiles inside Japan's GSI coverage; returns (svg, used_any)."""
    if not use_tiles or view.z < MIN_Z:
        return '', False
    out, used = [], False
    n = 2 ** view.z
    x0, x1 = int(view.ox // 256), int((view.ox + MAP[2]) // 256)
    y0, y1 = int(view.oy // 256), int((view.oy + MAP[3]) // 256)
    for ty in range(max(0, y0), min(n - 1, y1) + 1):
        for tx in range(x0, x1 + 1):
            px, py = MAP[0] + tx * 256 - view.ox, MAP[1] + ty * 256 - view.oy
            south, west = view.lat_lon(px, py + 256)
            north, east = view.lat_lon(px + 256, py)
            if east < JAPAN[1] or west > JAPAN[3] or north < JAPAN[0] or south > JAPAN[2]:
                continue
            data = fetch_tile(view.z, tx % n, ty, cache, fetch)
            if not data:
                continue
            used = True
            out.append(f'<image x="{px:.1f}" y="{py:.1f}" width="256" height="256" '
                       f'href="data:image/png;base64,{base64.b64encode(data).decode()}"/>')
    return ''.join(out), used


def nice_step(span):
    for step in (0.25, 0.5, 1, 2, 5, 10, 20):
        if span / step <= 8:
            return step
    return 30


def graticule(view):
    south, west = view.lat_lon(MAP[0], MAP[1] + MAP[3])
    north, east = view.lat_lon(MAP[0] + MAP[2], MAP[1])
    step = nice_step(max(east - west, north - south))
    out = []
    lon = math.ceil(west / step) * step
    while lon <= east:
        x, _ = view.xy(0, lon)
        out.append(f'<line x1="{x:.1f}" y1="{MAP[1]}" x2="{x:.1f}" y2="{MAP[1] + MAP[3]}"/>'
                   f'<text x="{x + 3:.1f}" y="{MAP[1] + MAP[3] - 6}" class="grid" stroke="none">{lon:g}°E</text>')
        lon += step
    lat = math.ceil(south / step) * step
    while lat <= north:
        _, y = view.xy(lat, 0)
        out.append(f'<line x1="{MAP[0]}" y1="{y:.1f}" x2="{MAP[0] + MAP[2]}" y2="{y:.1f}"/>'
                   f'<text x="{MAP[0] + 4}" y="{y - 3:.1f}" class="grid" stroke="none">{lat:g}°N</text>')
        lat += step
    return '<g stroke="#6f93a6" stroke-width="0.6" stroke-dasharray="3 4">' + ''.join(out) + '</g>'


def width(ch, mono=False):
    if ord(ch) >= 0x2E80:
        return 1.0
    return 0.62 if mono else 0.58


def wrap(text, max_em, max_lines, mono=False, words=False):
    lines, line, used = [], '', 0.0
    for ch in str(text):
        if ch == '\n':
            lines.append(line)
            line, used = '', 0.0
            continue
        if used + width(ch, mono) > max_em:
            cut = line.rfind(' ') if mono or words else -1
            if cut > 0:  # keep coded groups such as FEW005 whole
                lines.append(line[:cut])
                line = line[cut + 1:]
            else:
                lines.append(line)
                line = ''
            used = sum(width(c, mono) for c in line)
        line += ch
        used += width(ch, mono)
    lines.append(line)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:-1] + '…'
    return lines


def text_block(lines, x, y, size, leading, cls='', anchor='start'):
    return ''.join(f'<text x="{x}" y="{y + i * leading:.1f}" font-size="{size}" class="{cls}" text-anchor="{anchor}">{escape(l)}</text>'
                   for i, l in enumerate(lines))


def label(x, y, text, size=16, fill='#0b1d2a'):
    w = sum(width(c) for c in text) * size + 10
    return (f'<rect x="{x - w / 2:.1f}" y="{y - size - 4:.1f}" width="{w:.1f}" height="{size + 8}" rx="3" fill="{fill}" fill-opacity=".85"/>'
            f'<text x="{x:.1f}" y="{y - 1:.1f}" font-size="{size}" text-anchor="middle" font-weight="bold">{escape(text)}</text>')


def map_svg(timeline, scene, cache, use_tiles, fetch=None):
    view = View(focus_bounds(timeline, scene['focus']))
    tiles, used = tiles_svg(view, cache, use_tiles, fetch)
    parts = [f'<clipPath id="m"><rect x="{MAP[0]}" y="{MAP[1]}" width="{MAP[2]}" height="{MAP[3]}" rx="6"/></clipPath>',
             f'<g clip-path="url(#m)"><rect x="{MAP[0]}" y="{MAP[1]}" width="{MAP[2]}" height="{MAP[3]}" fill="#cfe2ea"/>', tiles,
             graticule(view)]
    for s in timeline['sigmets']:
        if len(s['coords']) < 3:
            continue
        pts = ' '.join('%.1f,%.1f' % view.xy(lat, lon) for lat, lon in s['coords'])
        strong = s['id'] == scene['focus']
        parts.append(f'<polygon points="{pts}" fill="{SIGMET_COLOR}" fill-opacity="{0.4 if strong else 0.18}" '
                     f'stroke="{SIGMET_COLOR}" stroke-width="{3 if strong else 1.5}"/>')
    route = ' '.join('%.1f,%.1f' % view.xy(lat, lon) for lat, lon in timeline['route'])
    parts.append(f'<polyline points="{route}" fill="none" stroke="#0b1d2a" stroke-width="7" stroke-opacity=".5"/>'
                 f'<polyline points="{route}" fill="none" stroke="#ffb703" stroke-width="4"/>')
    for w in timeline['waypoints']:
        x, y = view.xy(w['lat'], w['lon'])
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="#ffb703" stroke="#0b1d2a" stroke-width="1.5"/>' + label(x, y - 8, w['name'], 13))
    if timeline.get('sea'):
        x, y = view.xy(timeline['sea']['lat'], timeline['sea']['lon'])
        ring = 'stroke="#0b6e8a" stroke-width="3"' if scene['focus'] == 'sea' else 'stroke="#fff" stroke-width="2"'
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="8" fill="#4eafbd" {ring}/>' + label(x, y - 12, timeline['sea']['name'], 14, '#0b6e8a'))
    for role in ('departure', 'arrival'):
        a = timeline['airports'][role]
        x, y = view.xy(a['lat'], a['lon'])
        strong = scene['focus'] == f'airport:{role}'
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{10 if strong else 8}" fill="#fff" stroke="#0b1d2a" stroke-width="3"/>'
                     + label(x, y - 14, a['icao'], 20 if strong else 17))
    parts.append('</g>')
    parts.append(f'<rect x="{MAP[0]}" y="{MAP[1]}" width="{MAP[2]}" height="{MAP[3]}" rx="6" fill="none" stroke="#2b5566"/>')
    return ''.join(parts), used


def panel_svg(timeline, scene):
    x, y, w, h = PANEL
    out = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="#06161f" fill-opacity=".92" stroke="#2b5566"/>']
    cy, bottom = y + 28, y + h - 24  # a four-line caption covers the panel's lower edge
    refs = scene['refs'] or []
    if not refs:
        out.append(text_block(['この場面で表示する原文はありません。'], x + 16, cy, 15, 22, 'note'))
    for ref in refs:
        f = timeline['facts'].get(ref)
        if not f or cy > bottom - 20:
            continue
        head = '  '.join(str(v) for v in (f['type'], f.get('station') or f.get('name') or '', f.get('time_jst') or f.get('valid') or '') if v)
        head_lines = wrap(head, (w - 32) / 15, 2)
        out.append(text_block(head_lines, x + 16, cy, 15, 20, 'head'))
        cy += 20 * len(head_lines) + 4
        for item in f.get('lines') or []:
            if cy > bottom - 34:  # keep one line to say that the list is cut
                out.append(text_block(['…以降は原文で確認してください。区分は米国FAAの表示区分です。'], x + 16, cy, 13, 17, 'note'))
                cy = bottom
                break
            lines = wrap('・' + item, (w - 32) / 13, max(1, int((bottom - cy) // 17) - 1), words=True)  # never split a value
            out.append(text_block(lines, x + 16, cy, 13, 17))
            cy += 17 * len(lines) + 2
        if f.get('lines') and cy > bottom - 16:
            continue
        body = f.get('raw') or f.get('note') or 'データなし'
        lines = wrap(body, (w - 32) / 13.5, max(1, int((bottom - cy) // 18)), mono=bool(f.get('raw')))
        out.append(text_block(lines, x + 16, cy, 13.5, 18, 'raw' if f.get('raw') else 'note'))
        cy += 18 * len(lines) + 4
        if f.get('raw') and f.get('note') and cy < bottom - 20:
            lines = wrap(f['note'], (w - 32) / 13, max(1, min(3, int((bottom - cy) // 18))))
            out.append(text_block(lines, x + 16, cy, 13, 18, 'note'))
            cy += 18 * len(lines)
        cy += 14
    return ''.join(out)


def slide_svg(timeline, index, cache, use_tiles=True, fetch=None):
    scene = timeline['scenes'][index]
    map_part, used = map_svg(timeline, scene, cache, use_tiles, fetch)
    dep, arr = timeline['airports']['departure']['icao'], timeline['airports']['arrival']['icao']
    flight = f'{dep} → {arr}'
    for key in ('etd', 'eta'):
        t = timeline.get(key)
        flight += f"   {key.upper()} {t[5:7]}/{t[8:10]} {t[11:16]} JST" if t else ''
    credits = list(timeline['credits']) + (['地図: 国土地理院 淡色地図'] if used else [])
    ai_note = '原稿はAI生成です。' if timeline['ai_written'] else '原稿は定型文から自動作成しています。'
    size, leading = 22, 30
    caption = wrap(scene['narration'], (W - 120) / size, 4)
    if len(caption) > 3:  # a long narration gets smaller letters rather than a cut sentence
        size, leading = 18, 25
        caption = wrap(scene['narration'], (W - 120) / size, 4)
    cap_h = 22 + leading * len(caption)
    progress = (index + 1) / len(timeline['scenes'])
    title_w = sum(width(c) for c in scene['title']) * 21 + 28
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="{FONT}">
<style>text{{fill:#fff}} .grid{{fill:#3b5f72;font-size:11px}} .head{{fill:#9fd8e4;font-weight:bold}} .raw{{font-family:{MONO}}} .note{{fill:#ffcf70}} .muted{{fill:#c5d6dd}} .flight{{fill:#9fd8e4}}</style>
<rect width="{W}" height="{H}" fill="#0b1d2a"/>
<rect width="{W}" height="54" fill="#06161f"/>
<text x="22" y="35" font-size="22" font-weight="bold">AI気象ブリーフィング</text>
<text x="250" y="35" font-size="19" class="flight">{escape(flight)}</text>
<text x="{W - 22}" y="33" font-size="14" class="muted" text-anchor="end">データ収集 {escape(timeline['collected_at_jst'])}　作成 {escape(timeline['generated_at_jst'])}</text>
{map_part}
<rect x="32" y="78" width="{title_w:.0f}" height="36" rx="4" fill="#174d40"/>
<text x="46" y="104" font-size="21" font-weight="bold">{escape(scene['title'])}</text>
{panel_svg(timeline, scene)}
<rect x="40" y="{668 - cap_h}" width="{W - 80}" height="{cap_h}" rx="6" fill="#000" fill-opacity=".78"/>
{text_block(caption, W // 2, 668 - cap_h + 10 + size, size, leading, anchor='middle')}
<rect x="0" y="676" width="{W * progress:.0f}" height="4" fill="#4eafbd"/>
<rect x="0" y="680" width="{W}" height="40" fill="#06161f"/>
<text x="22" y="696" font-size="12" class="note" font-weight="bold">参考情報・意思決定の補助です。運航判断は航空局・気象庁の正式な航空気象情報、NOTAM、航行警報で確認してください。{ai_note}</text>
<text x="22" y="713" font-size="11" class="muted">{escape(' / '.join(credits))}</text>
</svg>'''


def run(cmd, timeout):
    done = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if done.returncode:
        raise RuntimeError('ffmpeg失敗: ' + done.stderr.decode(errors='replace')[-300:])


def render_video(timeline, workdir, wav_path, out_path, fps=5, use_tiles=True, fetch=None, log=lambda *_: None):
    """SVG slide per scene -> PNG (ffmpeg/librsvg) -> concat with narration -> MP4."""
    cache, entries = {}, []
    scenes = timeline['scenes']
    for i, scene in enumerate(scenes):
        svg, png = workdir / f'slide{i:02d}.svg', workdir / f'slide{i:02d}.png'
        svg.write_text(slide_svg(timeline, i, cache, use_tiles, fetch), encoding='utf-8')
        run(['ffmpeg', '-v', 'error', '-y', '-threads', '1', '-i', str(svg), '-frames:v', '1', str(png)], 120)
        start = 0.0 if i == 0 else scene['start']
        end = timeline['duration'] if i == len(scenes) - 1 else scenes[i + 1]['start']
        entries.append(f"file '{png.name}'\nduration {max(0.2, end - start):.3f}")
        log(i + 1, len(scenes))
    entries.append(f"file 'slide{len(scenes) - 1:02d}.png'")  # the concat demuxer needs the last file repeated
    listing = workdir / 'slides.txt'
    listing.write_text('\n'.join(entries) + '\n')
    run(['ffmpeg', '-v', 'error', '-y', '-threads', '2', '-f', 'concat', '-safe', '0', '-i', str(listing), '-i', str(wav_path),
         '-vf', f'fps={fps},format=yuv420p', '-c:v', 'libx264', '-preset', 'veryfast', '-tune', 'stillimage', '-crf', '24',
         '-c:a', 'aac', '-b:a', '96k', '-shortest', '-movflags', '+faststart', str(out_path)], 900)
    for path in list(workdir.glob('slide*.png')) + list(workdir.glob('slide*.svg')):
        path.unlink()
