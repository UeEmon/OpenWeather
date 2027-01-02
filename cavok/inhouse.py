"""The AI on the organisation's own server, and the switch between it and the AIs of the companies (providers.py).

Any server with OpenAI's chat completions will do (vLLM, Ollama, llama.cpp, LM Studio), and any model that reads pictures and keeps to a
JSON schema: neither is fixed here. Only the edition on the premises has it (edition.py). An administrator sets it on the settings screen;
before that the environment counts:

CAVOK_AI_MODE              inhouse (when empty), both or external
CAVOK_INHOUSE_URL          http://server:8000/v1
CAVOK_INHOUSE_MODEL        the name the server knows the model by
CAVOK_INHOUSE_CHECK_MODEL  another one for the fact check; empty means the same
CAVOK_INHOUSE_KEY          only when the server asks for one
CAVOK_INHOUSE_EFFORT       low, medium or high for a model that thinks; empty leaves it to the server, and some servers refuse anything else
CAVOK_INHOUSE_CHECK_EFFORT the same for the fact check, which some models do better with more thought
CAVOK_INHOUSE_TEMPERATURE  0 to 2, how much the answers vary; empty leaves it to the server
CAVOK_INHOUSE_CHECK_TEMPERATURE  the same for reading the charts and for the fact check
CAVOK_INHOUSE_LIMIT        the most tokens in one answer, with the thinking; empty leaves it to the server

What is made with this AI goes to no company: not for the check, not for the voice, and not when this AI fails.
"""
import base64
import json
import logging
import os
import random
import re
import ssl
import struct
import threading
import time
import urllib.parse
import zlib
from pathlib import Path

from . import edition

NAME, LABEL = 'inhouse', '部内AI'
MODES = {'inhouse': '部内の生成AIだけを使う', 'both': '資料ごとに選ぶ', 'external': '外部の生成AIだけを使う'}
FIELDS = {'mode': 'CAVOK_AI_MODE', 'url': 'CAVOK_INHOUSE_URL', 'model': 'CAVOK_INHOUSE_MODEL', 'check_model': 'CAVOK_INHOUSE_CHECK_MODEL', 'key': 'CAVOK_INHOUSE_KEY',
          'effort': 'CAVOK_INHOUSE_EFFORT', 'check_effort': 'CAVOK_INHOUSE_CHECK_EFFORT', 'limit': 'CAVOK_INHOUSE_LIMIT',
          'temperature': 'CAVOK_INHOUSE_TEMPERATURE', 'check_temperature': 'CAVOK_INHOUSE_CHECK_TEMPERATURE'}
EFFORTS = {'': 'サーバーに任せる', 'low': '短い', 'medium': 'ふつう', 'high': '長い'}
SILENCE = 1800  # seconds without a word: a small server reads the charts for long before it begins to write
CHECKS = ('fact_check', 'video_check', 'checker_trial')  # the steps that judge a text
EXACT = (*CHECKS, 'chart_reading')  # the steps that only tell what is there
VARIES = re.compile(r'[01](\.\d{1,2})?|2(\.0{1,2})?')
# Many servers hold the model to the schema without showing it. A model that believes an object is complete then finds only spaces allowed, and writes them for ever.
SHAPE = '\n\n答えは、次の形のJSONだけにする。項目は1つも省かず、この名前と順で書く。該当するものがない項目は、空の文字列""か空の配列[]にする。\n'
LOOP = 800  # letters at the end of an answer in which a circle is looked for
PENALTIES = .3, .6  # presence_penalty of the further tries: it does not grow with the length, as frequency_penalty does, and leaves long texts readable
LONGEST = 2 * 3600  # for one answer; a model that repeats itself would otherwise never end
_lock = threading.Lock()


class Failed(RuntimeError):
    """Why there is no answer, in words for the screen."""


class Endless(Failed):
    """The answer reached the limit, or went in circles. Now and then a model does not stop; asked once more, it usually does."""

    def __init__(self, text, circled=False):
        super().__init__(text)
        self.circled = circled


# ---- the switch ----
def file():
    return Path(os.environ.get('CAVOK_DATA', '/data')) / 'settings' / 'inhouse.json'


def settings():
    """What is set, with the key. A file that cannot be read counts as 'inhouse' without a server, so that nothing goes out by mistake."""
    found = {k: os.environ.get(name, '').strip() for k, name in FIELDS.items()}
    try:
        saved = json.loads(file().read_text(encoding='utf-8'))
        found.update({k: saved[k] for k in FIELDS if isinstance(saved.get(k), str)})
    except FileNotFoundError:
        pass
    except (OSError, ValueError, AttributeError):
        logging.error('settings of the in-house AI cannot be read')
        found = dict.fromkeys(FIELDS, '')
    return {**found, 'mode': found['mode'] if found['mode'] in MODES else 'inhouse'}


def mode():
    return settings()['mode'] if edition.onprem() else 'external'


def allowed(name):
    """Whether the switch lets this AI be used at all, set up or not."""
    now = mode()
    return now == 'both' or (name == NAME) == (now == 'inhouse')


def configured():
    now = settings()
    return allowed(NAME) and bool(now['url'] and now['model'])


def side(writer):
    """none, inhouse or external: documents of these three kinds take very different times and money."""
    return writer if writer in ('none', NAME) else 'external'


def inside(writer):
    """Whether what this AI is asked for stays with the organisation's own, as the switch stands now."""
    return mode() == 'inhouse' or writer == NAME and allowed(NAME)


def status():
    """For the administrator's screen: everything but the key."""
    now = settings()
    key = now.pop('key')
    return {**now, 'mode': mode(), 'modes': MODES, 'efforts': EFFORTS, 'key': {'set': bool(key), 'hint': '…' + key[-4:] if len(key) > 8 else ''}}


def save(data):
    """data: the fields as the screen sends them. The key stays as it is unless one is sent; '' removes it."""
    if not edition.onprem():
        raise ValueError('部内の生成AIは、オンプレ版で使えます。')
    if not isinstance(data, dict) or set(data) - set(FIELDS) or any(not isinstance(v, str) or len(v) > 500 or not v.isprintable() for v in data.values()):
        raise ValueError('部内の生成AIの設定の形式が不正です。')
    with _lock:
        now = {**settings(), **{k: v.strip() for k, v in data.items()}}
        now['url'] = now['url'].rstrip('/')
        if now['mode'] not in MODES:
            raise ValueError('使う生成AIの指定が不正です。')
        if now['effort'] not in EFFORTS or now['check_effort'] not in EFFORTS or now['limit'] and not re.fullmatch(r'[1-9]\d{3,5}', now['limit']):
            raise ValueError('考える長さと、出力の上限（1,000〜999,999トークン）を確かめてください。')
        if any(now[k] and not VARIES.fullmatch(now[k]) for k in ('temperature', 'check_temperature')):
            raise ValueError('答えのばらつき（temperature）は、0〜2の数で入れてください。')
        if now['url']:
            try:
                parts = urllib.parse.urlsplit(now['url'])
                good = parts.scheme in ('http', 'https') and parts.hostname and parts.port != 0 and not (parts.username or parts.query or parts.fragment) and ' ' not in now['url']
            except ValueError:
                good = False
            if not good:
                raise ValueError('サーバーのアドレスは、http://サーバー名:8000/v1 のように入れてください。')
        if now['mode'] != 'external' and not (now['url'] and now['model']):
            raise ValueError('部内の生成AIを使うには、サーバーのアドレスとモデルの名前が要ります。')
        target = file()
        target.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(target.parent, 0o700)
        part = target.with_name(target.name + '.tmp')
        with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as f:
            json.dump(now, f, ensure_ascii=False)
        os.replace(part, target)
    return status()


# ---- asking ----
def client(now, silence=SILENCE):
    """Straight to the server: the proxy of the environment, which leads out of the premises, is not used, and no redirection is followed."""
    import httpx2
    import openai
    return openai.OpenAI(api_key=now['key'] or 'none', base_url=now['url'], max_retries=1,
                         http_client=httpx2.Client(trust_env=False, follow_redirects=False, verify=ssl.create_default_context(), timeout=httpx2.Timeout(silence, connect=10)))


def failed(exc):
    import openai
    code = getattr(exc, 'status_code', None)
    logging.warning('in-house AI: %s %s', type(exc).__name__, str(exc)[:300])
    if isinstance(exc, openai.APITimeoutError):
        return Failed(f'{LABEL}: 時間内に答えませんでした。サーバーの負荷と、モデルの大きさを確かめてください。')
    if code is None:
        return Failed(f'{LABEL}: サーバーにつながりません。サーバーが動いているかと、設定画面のアドレスを確かめてください。')
    why = {401: 'サーバーのキーが違います。管理者が設定画面で入れ直してください。', 403: 'サーバーが使うことを許しませんでした。管理者がキーの権限を確かめてください。',
           404: 'モデルかアドレスが見つかりません。管理者が設定画面で確かめてください。'}.get(code)
    if not why:
        why = 'サーバーの側で障害か混雑が起きています。' if code >= 500 or code == 429 else '頼みが受け付けられませんでした。モデルが図を読めないか、一度に送れる図の枚数か読める長さが足りないことがあります。管理者が設定画面の「確かめる」で調べてください。'
    return Failed(f'{LABEL}: {why}（{code}）')


def outline(schema):
    """The names and the order of a schema, without the long lists of allowed ids."""
    kind = schema['type']
    if kind == 'object':
        return '{' + ', '.join(f'"{k}": {outline(v)}' for k, v in schema['properties'].items()) + '}'
    return f"[{outline(schema['items'])}, …]" if kind == 'array' else {'string': '"…"', 'boolean': 'true/false'}.get(kind, '0')


def request_of(now, model, system, parts, schema=None, name='answer', penalty=0):
    """parts: text, or the path of a PNG."""
    listed = [{'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + base64.standard_b64encode(p.read_bytes()).decode()}} if isinstance(p, Path) else {'type': 'text', 'text': str(p)} for p in parts]
    effort, varies = now['check_effort' if name in CHECKS else 'effort'], now.get('check_temperature' if name in EXACT else 'temperature') or ''
    return {'model': model, 'messages': [{'role': 'system', 'content': system + (SHAPE + outline(schema) if schema else '')}, {'role': 'user', 'content': listed}], 'stream': True, 'stream_options': {'include_usage': True},
            **({'reasoning_effort': effort} if effort else {}), **({'temperature': float(varies)} if VARIES.fullmatch(varies) else {}), **({'presence_penalty': penalty} if penalty else {}), **({'max_tokens': int(now['limit'])} if now['limit'].isdigit() else {}),
            **({'response_format': {'type': 'json_schema', 'json_schema': {'name': name, 'schema': schema, 'strict': True}}} if schema else {})}


def thoughtless(pieces):
    """Without the thinking that some servers leave at the beginning of the answer."""
    held, state = '', 'begin'
    for piece in pieces:
        if state == 'answer':
            yield piece
            continue
        held += piece
        if state == 'begin':
            begun = held.lstrip()
            if '<think>'.startswith(begun[:7]) and len(begun) < 7:
                continue
            state = 'thinking' if begun.startswith('<think>') else 'answer'
        if state == 'thinking' and '</think>' in held:
            held, state = held.split('</think>', 1)[1].lstrip(), 'answer'
        if state == 'answer' and held:
            yield held
            held = ''
    if state == 'begin' and held:
        yield held


def circles(text):
    """Does the end of the text only repeat itself, or hold nothing but spaces? Such an answer never ends."""
    end = text[-LOOP:]
    if len(end) < LOOP:
        return False
    return not end[-LOOP // 2:].strip() or any(end[step:] == end[:-step] for step in range(1, LOOP // 4 + 1))


def stream(system, parts, done, model=None, schema=None, name='answer', now=None, silence=SILENCE, penalty=0):
    """Yield the answer piece by piece, then done(usage). An answer that did not finish raises at the end."""
    import openai
    now = now or settings()
    ended = usage = None
    tail, fresh = '', 0
    until = time.time() + LONGEST

    def pieces():
        nonlocal ended, usage, tail, fresh
        with client(now, silence) as link, link.chat.completions.create(**request_of(now, model or now['model'], system, parts, schema, name, penalty)) as chunks:
            for chunk in chunks:
                if time.time() > until:
                    raise Failed(f'{LABEL}: 答えが終わらないため、止めました。')
                usage = chunk.usage or usage
                for choice in chunk.choices:
                    ended = choice.finish_reason or ended
                    if choice.delta.content:
                        yield choice.delta.content
                        tail, fresh = (tail + choice.delta.content)[-LOOP:], fresh + len(choice.delta.content)
                        if fresh >= LOOP // 4:
                            fresh = 0
                            if circles(tail):
                                ended = 'loop'
                                return
    some = False
    try:
        for piece in thoughtless(pieces()):
            some = True
            yield piece
    except openai.OpenAIError as exc:
        raise failed(exc) from exc
    except OSError as exc:
        raise Failed(f'{LABEL}: サーバーにつながりません。') from exc
    except Exception as exc:
        if type(exc).__module__.startswith('httpx'):  # cut off in the middle of the answer
            raise Failed(f'{LABEL}: 答えの途中で通信が切れました。') from exc
        raise
    done(usage)
    if ended != 'stop' or not some:
        if ended == 'loop':
            raise Endless(f'{LABEL}: 同じ言葉を繰り返して終わらないため、途中で止めました。もう一度作るか、別のモデルで試してください。', circled=True)
        raise (Endless if ended == 'length' else Failed)(f'{LABEL}: ' + ('答えが長さの上限で切れました。設定画面の出力の上限か、サーバーで一度に扱える長さを増やすか、考える長さを短くしてください。' if ended == 'length' else '応答が完了しませんでした。'))


KINDS = {'object': dict, 'array': list, 'string': str, 'boolean': bool, 'integer': int, 'number': (int, float)}


def fits(value, schema):
    """Does the value have the shape of the schema? Not every server holds its model to it."""
    kind = schema['type']
    if not isinstance(value, KINDS[kind]) or kind in ('integer', 'number') and isinstance(value, bool) or 'enum' in schema and value not in schema['enum']:
        return False
    if kind == 'object':
        return all(k in value for k in schema.get('required', ())) and all(k in schema['properties'] and fits(v, schema['properties'][k]) for k, v in value.items())
    return kind != 'array' or all(fits(v, schema['items']) for v in value)


def ask(system, parts, schema, name, done, **more):
    """An answer that does not end is asked for again, with a light penalty on words said before. A circle is noticed early and may be
    tried twice more; one that filled the whole limit only once more, as that takes long."""
    for penalty in (0, *PENALTIES):
        try:
            text = ''.join(stream(system, parts, done, schema=schema, name=name, penalty=penalty, **more))
            break
        except Endless as exc:
            if penalty == PENALTIES[-1] or penalty and not exc.circled:
                raise
    try:
        answer = json.loads(text)
    except ValueError:
        answer = None
    if not fits(answer, schema):
        raise Failed(f'{LABEL}: 決めた形で答えませんでした。JSONスキーマに従えるサーバーとモデルが要ります。')
    return answer


# ---- trying it ----
COLOURS = {'red': (220, 30, 30), 'green': (20, 150, 60), 'blue': (30, 60, 220), 'yellow': (250, 220, 40)}
TRY_SILENCE = 900
PICTURES, LINES = 24, 1700  # about what one full document sends: its charts, and its reports and references


def painted(rgb, width=1200, height=900):
    """A PNG of one colour."""
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress((b'\0' + bytes(rgb) * width) * height)) + chunk(b'IEND', b'')


def shape(**fields):
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


def attempt(folder, now=None, silence=TRY_SILENCE):
    """Yield {'name', 'ok', 'told'} for each thing a document needs of the server and its models, as each is found out. Nothing of a flight is sent."""
    now, word, colour = now or settings(), {'type': 'string'}, {'type': 'string', 'enum': [*COLOURS, 'unknown']}
    if not (now['url'] and now['model']):
        yield {'name': '設定', 'ok': False, 'told': 'サーバーのアドレスとモデルの名前を入れて、保存してください。'}
        return
    models = list(dict.fromkeys(m for m in (now['model'], now['check_model']) if m))
    import openai
    try:
        with client(now, 30) as link:
            held = [m.id for m in link.models.list()]
    except openai.OpenAIError as exc:
        yield {'name': 'サーバーへの接続', 'ok': False, 'told': str(failed(exc))}
        return
    lost = [m for m in models if m not in held]
    yield {'name': 'サーバーへの接続', 'ok': not lost, 'told': f"{'、'.join(lost)} がありません。サーバーにあるモデル: {'、'.join(held[:20]) or 'なし'}" if lost else 'つながりました。'}
    if lost:
        return
    order = random.sample(list(COLOURS), 3)
    files = {}
    for name, rgb in COLOURS.items():
        files[name] = Path(folder) / f'{name}.png'
        files[name].write_bytes(painted(rgb))
    signs = [str(random.randint(1000, 9999)) for _ in range(3)]
    lines = [f'{i:04d} RJTT {i % 28 + 1:02d}{i % 24:02d}00Z 34012KT 9999 FEW030 SCT200 12/03 Q1013 東京国際空港の観測' for i in range(LINES)]
    for at, name, sign in zip((3, LINES // 2, LINES - 3), 'ABC', signs):
        lines[at] = f'{at:04d} 合言葉{name}は {sign} です'

    def pictures():
        shown = shape(first=colour, second=colour, third=colour)
        return [files[c] for c in order], '3枚の図の色を、順に答えてください。見えなければ unknown としてください。', shown, dict(zip(('first', 'second', 'third'), order))

    def long():
        return [*[files[c] for c in [*COLOURS] * (PICTURES // 4)], '\n'.join(lines)], '文章にある合言葉A、B、Cの4桁の数字を答えてください。', shape(a=word, b=word, c=word), dict(zip('abc', signs))
    for model in models:
        of = f'（{model}）' if len(models) > 1 else ''
        for name, make, bad in (('図を読む', pictures, '図の色を読めませんでした。図を読めるモデルを選んでください。気象図を読めないモデルでは、資料を作れません。'),
                                ('資料1件分の長さを読む', long, '長い文章の一部が読まれていません。サーバーの設定で、一度に読める長さ（コンテキスト長）を増やしてください。')):
            parts, task, form, right = make()
            began, used = time.time(), []
            try:
                answer = ask('指示に、決められた形で答えてください。', [*parts, task], form, 'attempt', used.append, model=model, now=now, silence=silence)
            except Failed as exc:
                yield {'name': name + of, 'ok': False, 'told': str(exc)}
                break
            good = {k: v.strip() for k, v in answer.items()} == right
            tokens = getattr(used[0], 'prompt_tokens', None) if used else None
            yield {'name': name + of, 'ok': good, 'told': (f'読めました（{time.time() - began:.0f}秒' + (f'、{tokens:,}トークン' if tokens else '') + '）。') if good else bad}
            if not good:
                break
