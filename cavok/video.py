"""The briefing video: slides with the document's own text and charts, narrated and encoded by ffmpeg.

It says nothing that is not in the finished document, so the text has already
been checked there. No browser and no GPU: each slide is one SVG picture.
"""
import base64
import subprocess
from xml.sax.saxutils import escape

from . import speech
from .flight import ROLES, jst
from .mapsvg import FONT

W, H, FPS = 1280, 720, 5
PICTURE = (20, 66, 800, 484)
PANEL = (836, 66, 424, 484)
MONO = "'Noto Sans Mono CJK JP','DejaVu Sans Mono',monospace"
PAGE_CHARS, MAX_POINTS = 150, 6
LEVELS = {'warning': ('警戒', '#ffb4a8'), 'caution': ('注意', '#ffd98a'), 'info': ('参考', '#a9dcea')}
CLOSING = 'NOTAMと航行警報は、この資料には含まれていません。出発の前に、航空局と気象庁の正式な情報で確認してください。この動画は参考情報です。'


def width(ch, mono=False):
    return 1.0 if ord(ch) >= 0x2E80 else 0.62 if mono else 0.58


def wrap(text, max_em, max_lines, mono=False):
    lines, line, used = [], '', 0.0
    for ch in str(text):
        if ch == '\n':
            lines.append(line)
            line, used = '', 0.0
            continue
        if used + width(ch, mono) > max_em:
            cut = line.rfind(' ') if line and ord(ch) < 0x2E80 else -1
            if cut > len(line) // 2:  # keep coded groups and words whole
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


def block(lines, x, y, size, leading, cls='', anchor='start'):
    return ''.join(f'<text x="{x}" y="{y + i * leading:.1f}" font-size="{size}" class="{cls}" text-anchor="{anchor}">{escape(t)}</text>' for i, t in enumerate(lines))


def pages(text):
    """Sentences grouped so that each caption fits on one slide."""
    out = ['']
    for sentence in (s + '。' for s in text.replace('\n', '').split('。') if s.strip()):
        if out[-1] and len(out[-1]) + len(sentence) > PAGE_CHARS:
            out.append('')
        out[-1] += sentence
    return [p for p in out if p]


def scenes(document):
    """Slides in the order of the document: overview, points, airports, route, closing."""
    result, facts = document['result'], {f['id']: f for f in document['facts']}
    pictures = {c['id']: c for c in document['charts'] if c['available']}
    out = []

    def scene(title, text, chart=None, level=None, notes=(), raws=()):
        for part in pages(text):
            out.append({'title': title, 'narration': part, 'chart': pictures.get(chart), 'level': level, 'notes': [n for n in notes if n],
                        'raws': [facts[r]['raw'] for r in raws if r in facts and facts[r].get('raw')][:3]})

    scene('全体の見通し', result['headline'], notes=result['summary'])
    for p in result['points'][:MAX_POINTS]:
        scene(p['title'], '。'.join(t.rstrip('。') for t in (p['analysis'], p['impact']) if t) + '。', (p['charts'] or [None])[0], p['level'], [p['when'], p['check']], p['facts'])
    for a in result['airports']:
        airport = document['airports'][a['role']]
        near = airport.get('near') or {}
        report = lambda kind: f"{kind}:{near[kind]['icao'] if kind in near else airport['icao']}"
        own = {c.get('id'): c for c in document['charts']}.get(f"chart:aerodrome-{airport['icao']}")
        codes = [airport['icao']] if own else [n['icao'] for n in near.values()]
        chart = next((f'chart:aerodrome-{c}' for c in codes if f'chart:aerodrome-{c}' in pictures), None)
        scene(f"{ROLES[a['role']]} {airport['name']}", a['explanation'], chart, raws=[report('metar'), report('taf')])
    if result['route']:
        scene('経路と上空', result['route']['explanation'], (result['route']['charts'] or ['chart:sigwx'])[0])
    scene('確認すること', CLOSING)
    return out


def slide(document, listed, index, folder):
    s = listed[index]
    req, (x, y, w, h), (px, py, pw, ph) = document['request'], PICTURE, PANEL
    if s['chart']:
        c = s['chart']
        name, credit = c['file'], c['credit']
        shown = c['name'] + (f"　対象 {c['valid_jst']}" if c['valid_jst'] else f"　発表 {c['issued_jst']}")
    else:
        name, credit, shown = document['route_map']['file'], document['route_map']['credit'], '経路'
    image = base64.b64encode((folder / name).read_bytes()).decode()
    ends = [a['icao'] if a['icao'].isalpha() else a['name'] for a in (document['airports'][r] for r in ('departure', 'arrival'))]
    flight = f"{ends[0]} → {ends[1]}　{req['etd'][5:10].replace('-', '/')} {req['etd'][11:16]}〜{req['eta'][11:16]} JST"
    panel, cy = [], py + 34
    if s['level']:
        word, color = LEVELS[s['level']]
        panel.append(f'<text x="{px + 18}" y="{cy}" font-size="18" font-weight="bold" style="fill:{color}">{word}</text>')
        cy += 32
    title = wrap(s['title'], (pw - 36) / 24, 3)
    panel.append(block(title, px + 18, cy, 24, 32, 'title'))
    cy += 32 * len(title) + 10
    for note in s['notes']:
        lines = wrap(note, (pw - 36) / 17, max(1, int((py + ph - cy) // 25)))
        if cy + 25 * len(lines) > py + ph:
            break
        panel.append(block(lines, px + 18, cy, 17, 25))
        cy += 25 * len(lines) + 9
    for raw in s['raws']:
        room = int((py + ph - cy - 6) // 18)
        if room < 2:
            break
        lines = wrap(raw, (pw - 36) / 13, room, mono=True)
        panel.append(block(lines, px + 18, cy, 13, 18, 'raw'))
        cy += 18 * len(lines) + 9
    caption = wrap(s['narration'], (W - 110) / 21, 4)
    result = document['result']
    made = f"解説 {result['by']['label']}（{result['by']['model']}）" if result['by'] else '解説 AIを使わず規則で作成'
    return f'''<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="{FONT}" xml:lang="ja">
<style>text{{fill:#fff}} .title{{font-weight:bold}} .raw{{font-family:{MONO};fill:#c9dbe3}} .muted{{fill:#b9ccd6}}</style>
<rect width="{W}" height="{H}" fill="#10242f"/>
<text x="22" y="38" font-size="23" font-weight="bold">CAVOK</text>
<text x="122" y="37" font-size="19">{escape(flight)}</text>
<text x="{W - 22}" y="36" font-size="14" class="muted" text-anchor="end">データ {escape(document['collected_at_jst'])}</text>
<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="#fff"/>
<image x="{x}" y="{y}" width="{w}" height="{h}" preserveAspectRatio="xMidYMid meet" href="data:image/png;base64,{image}"/>
<rect x="{x}" y="{y + h - 28}" width="{w}" height="28" fill="#10242f" fill-opacity=".86"/>
<text x="{x + 10}" y="{y + h - 9}" font-size="14">{escape(shown)}</text>
{''.join(panel)}
{block(caption, W // 2, 582, 21, 28, anchor='middle')}
<rect x="0" y="684" width="{W * (index + 1) / len(listed):.0f}" height="3" fill="#ffb000"/>
<text x="22" y="703" font-size="12" class="muted">{escape(credit or '図: CAVOK')}</text>
<text x="{W - 22}" y="703" font-size="12" class="muted" text-anchor="end">{escape(made)}　{escape(document['voice_credit'])}　参考情報です</text>
</svg>'''


def run(command, timeout):
    done = subprocess.run(command, capture_output=True, timeout=timeout)
    if done.returncode:
        raise RuntimeError('ffmpeg: ' + done.stderr.decode(errors='replace')[-300:])


def make(document, folder, voice, progress=lambda *_: None):
    """Write video.mp4 into the document's folder and return its length in seconds."""
    document = {**document, 'collected_at_jst': jst(document['collected_at']), 'voice_credit': speech.credit(voice)}
    listed, wav, made = scenes(document), folder / 'narration.wav', []
    try:
        times, seconds = speech.narrate(voice, listed, wav, speech.keeping(folder / 'speech'), progress=lambda n: progress('speaking', n, len(listed)))
        entries = []
        for i in range(len(listed)):
            svg, png = folder / f'slide{i:02d}.svg', folder / f'slide{i:02d}.png'
            made += [svg, png]
            svg.write_text(slide(document, listed, i, folder), encoding='utf-8')
            run(['ffmpeg', '-v', 'error', '-y', '-threads', '1', '-i', str(svg), '-frames:v', '1', str(png)], 120)
            end = times[i + 1]['start'] if i + 1 < len(listed) else seconds
            entries.append(f"file '{png.name}'\nduration {max(0.2, end - (times[i]['start'] if i else 0)):.3f}")
            progress('rendering', i + 1, len(listed))
        entries.append(f"file 'slide{len(listed) - 1:02d}.png'")  # the concat demuxer needs the last file repeated
        order = folder / 'slides.txt'
        made.append(order)
        order.write_text('\n'.join(entries) + '\n')
        part = folder / 'video.part.mp4'
        made.append(part)
        run(['ffmpeg', '-v', 'error', '-y', '-threads', '2', '-f', 'concat', '-safe', '0', '-i', str(order), '-i', str(wav),
             '-vf', f'fps={FPS},format=yuv420p', '-c:v', 'libx264', '-preset', 'veryfast', '-tune', 'stillimage', '-crf', '24',
             '-c:a', 'aac', '-b:a', '96k', '-shortest', '-movflags', '+faststart', str(part)], 900)
        part.replace(folder / 'video.mp4')
        speech.forget(folder / 'speech')
        return seconds
    finally:
        for path in [wav, *made]:
            path.unlink(missing_ok=True)
