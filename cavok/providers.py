"""Claude / ChatGPT (OpenAI) / Gemini, and the organisation's own AI (inhouse.py), behind one small interface.

Each step (analysis, fact check, questions, speech) picks a provider by name, so the operator can combine them per purpose.
Input is a list of parts: text, or the path of a PNG chart. Model IDs are settings:
change them in the environment when a provider retires or renames a model.
"""
import base64
import contextlib
import contextvars
import hashlib
import io
import json
import logging
import os
import re
import threading
import time
import wave
from pathlib import Path

from . import batches, guides, inhouse, router

MODELS = {
    'claude': os.environ.get('CLAUDE_MODEL', 'claude-opus-5-6'),
    'openai': os.environ.get('OPENAI_MODEL') or 'gpt-6.1-sol',
    'gemini': os.environ.get('GEMINI_MODEL', 'gemini-3.8-flash'),
}
# The first draft of the video script. Code and a second AI check it, and the model above writes the next one when they object.
SCRIPT_MODELS = {'claude': os.environ.get('CLAUDE_SCRIPT_MODEL') or 'claude-sonnet-5-6'}
# The model that checks what another AI wrote, where it is not the usual one. Terra found nearly as many planted errors as Sol at half
# the price, and more than Gemini (trial.py).
CHECK_MODELS = {'openai': os.environ.get('OPENAI_CHECK_MODEL') or 'gpt-6.1-terra'}
# How much is spent on the explanations. 'light' saves with a cheaper model, or with less thought where the provider has none here,
# and leaves the fact check to Gemini where ChatGPT is not the usual checker. What the check looks at is the same for all of them.
QUALITY = {
    'high': {'label': '高め', 'effort': 'high', 'revisions': 2},
    'standard': {'label': '標準'},
    'light': {'label': '節約', 'effort': 'low', 'checker': 'gemini', 'models': {'claude': os.environ.get('CLAUDE_LIGHT_MODEL') or 'claude-sonnet-5-6'}},
}
TTS_MODELS = {
    'openai': os.environ.get('OPENAI_TTS_MODEL', 'gpt-4o-mini-tts'),
    'gemini': os.environ.get('GEMINI_TTS_MODEL', 'gemini-3.8-flash-tts'),
}
TTS_ENDS = {'gpt-4o-mini-tts': '2027-01-06'}  # the day on which the service stops a model
KEYS = {
    'claude': ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'),
    'openai': ('OPENAI_API_KEY',),
    'gemini': ('GEMINI_API_KEY', 'GOOGLE_API_KEY'),
}
LABELS = {'claude': 'Claude', 'openai': 'ChatGPT', 'gemini': 'Gemini', inhouse.NAME: inhouse.LABEL}
NAMES = {**{k: LABELS[k] for k in KEYS}, router.NAME: router.LABEL}  # everything a person may have a key of
RETRY_SECONDS = 10
CACHE_SECONDS = 280  # Claude keeps a marked beginning for 5 minutes from the start of the request
TTS_SEED = 1  # Gemini draws a new seed for every request when none is given, and the same voice can then sound like another person
TTS_INSTRUCTIONS = ('日本語の航空気象ブリーフィングを、{manner}読み上げてください。数字と地名は、はっきり発音してください。'
                    '時刻は4桁の数字で、1桁ずつ書いてあります。「ヒトマルマルマル」（10:00）や「フタヒトマルマル」（21:00）のように同じ音が続いても、省いたり増やしたりせず、書いてあるとおりに全て読んでください。'
                    '「ニジュウロクニチ。ヒトナナフタマル」（26日 17:20）のように、日付の後の「。」は日付と時刻の区切りです。つなげて読まず、日付を言い終えてから一拍おいて、時刻を読み始めてください。'
                    '片仮名で書いた数字は、ほかの読みに変えないでください（「フタジュウノット」を「ニジュウノット」と言い換えない）。'
                    '高さも同じで、「センフィート」（1,000ft）を「イッセン」、「フタセンフィート」（2,000ft）を「ニセン」、「サンゼンフィート」（3,000ft）を「サンセン」と読まないでください。'
                    '「ジャク」「ナミ」「キョウ」は、弱・並・強という強さの名称です。「キョウの乱気流」は「強の乱気流」であり、「今日」の調子では読まないでください。')


def writing(provider, quality):
    """{'model'} or {'effort'} for the explanations of this quality, or neither for the usual ones."""
    wanted = QUALITY[quality]
    if model := wanted.get('models', {}).get(provider):
        return {'model': model}
    return {'effort': wanted['effort']} if 'effort' in wanted else {}


def usual(provider):
    """The model of this provider when nothing else is asked for."""
    return inhouse.settings()['model'] if provider == inhouse.NAME else MODELS[provider]


def checking(provider):
    """{'model'} for a check by this provider, or nothing for its usual model."""
    if provider == inhouse.NAME:
        other = inhouse.settings()['check_model']
        return {'model': other} if other else {}
    return {'model': CHECK_MODELS[provider]} if provider in CHECK_MODELS else {}


class ProviderError(RuntimeError):
    pass


def explain(exc):
    """The reason an AI call failed, in words for the screen. The service's own message stays in the log: it can quote part of a key."""
    if isinstance(exc, (ProviderError, inhouse.Failed)):
        return str(exc)
    if isinstance(exc, router.Failed):
        why = {401: 'つながりが切れています。設定画面でつなぎ直してください。', 402: '残高が足りません。OpenRouterの画面で入金してください。',
               403: 'このキーでは使えません。OpenRouterの画面で、キーの上限額を確かめてください。', 404: '条件に合うAIが見つかりません。OpenRouterの画面で、プライバシーの設定を確かめてください。',
               429: '混み合っています。数分待ってから、もう一度お試しください。'}.get(exc.code)
        if exc.code is None:
            return f'{router.LABEL}につながりませんでした。少し待ってから、もう一度お試しください。'
        return f"{router.LABEL}: {why or ('AIの会社の側で障害か混雑が起きています。少し待ってから、もう一度お試しください。' if exc.code >= 500 else '頼み方が受け付けられませんでした。CAVOKの修正が必要です。')}（{exc.code}）"
    module = type(exc).__module__
    name = next((LABELS[k] for k, package in (('gemini', 'google.genai'), ('openai', 'openai'), ('claude', 'anthropic')) if module.startswith(package)), None)
    if not name:
        return None
    code, told = getattr(exc, 'code', None) if name == 'Gemini' else getattr(exc, 'status_code', None), str(exc)
    if not isinstance(code, int):
        return f'{name}につながりませんでした。少し待ってから、もう一度お試しください。'
    if code == 401 or 'API_KEY_INVALID' in told:
        why = 'APIキーが正しくありません。設定画面で入れ直してください。'
    elif code == 429 and re.search(r'PerDay|insufficient_quota', told):
        why = '今日の回数か、料金の上限に達しました。別のAIを選ぶか、AIの会社の画面で上限を確かめてください。'
    elif code == 429:
        why = '短い時間に頼める回数の上限に達しました。数分待ってから、もう一度お試しください。'
    elif code == 402 or 'credit balance' in told:
        why = '残高が足りません。AIの会社の画面で確かめてください。'
    elif code == 403:
        why = 'このキーでは使えません。AIの会社の画面で、キーの権限を確かめてください。'
    elif code == 404:
        why = '指定したモデルが見つかりません。モデルの名前が変わったか、このキーでは使えません。'
    elif code >= 500:
        why = 'AIの会社の側で障害か混雑が起きています。少し待ってから、もう一度お試しください。'
    else:
        why = '頼み方が受け付けられませんでした。CAVOKの修正が必要です。'
    return f'{name}: {why}（{code}）'


# Everybody pays for their own AI: each person's keys are entered on the settings screen and used only for that
# person's work. They live in the data volume (not in Git, not in the daily backup), readable only by the service
# user. The API never returns a saved key, not even to an administrator.
# The first administrator also has the keys of the environment, and those saved before there were users.
FIRST = 1
_person = contextvars.ContextVar('person', default=None)  # nobody: work that does not say for whom it is gets no key
_fund = contextvars.ContextVar('fund', default=None)  # the donor (sponsors.py) whose allowance pays; the keys are then the operator's


@contextlib.contextmanager
def paid_by(uid, fund=None):
    """The AI calls inside use this person's keys, or the operator's when an allowance pays. Work from before there were users (None) is the first administrator's."""
    before, purse = _person.set(uid or FIRST), _fund.set(fund)
    try:
        yield
    finally:
        _person.reset(before)
        _fund.reset(purse)


def payer():
    return _person.get()


def fund():
    return _fund.get()


def _holder():
    """Whose keys are used."""
    return FIRST if _fund.get() else _person.get()


_keys_lock = threading.Lock()
KEY_PATTERN = re.compile(r'^[\x21-\x7e]{10,300}$')


def keys_file():
    uid = _holder()
    return Path(os.environ.get('CAVOK_DATA', '/data')) / 'settings' / ('keys.json' if uid == FIRST else f'keys-{uid}.json')


def _saved():
    if _person.get() is None:
        return {}
    try:
        data = json.loads(keys_file().read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        return {}
    return {k: v for k, v in data.items() if k in NAMES and isinstance(v, str) and v} if isinstance(data, dict) else {}


def api_key(name):
    """The key of the person this work is for: the one saved on the screen, else (first administrator only) the environment."""
    saved = _saved().get(name)
    if saved:
        return saved
    if _holder() != FIRST:
        return None
    return next((os.environ[k] for k in KEYS.get(name, ()) if os.environ.get(k)), None)


def routed(name):
    """Whether this AI is reached through OpenRouter: the person has connected it and has no key of the AI's own company."""
    return name in KEYS and not api_key(name) and bool(api_key(router.NAME))


def key_status():
    """Where each key comes from, with only its last 4 characters."""
    saved = _saved()
    out = {}
    for name in NAMES:
        key = api_key(name)
        out[name] = {'label': NAMES[name], 'set': bool(key), 'source': 'screen' if name in saved else ('env' if key else None),
                     'hint': ('…' + key[-4:]) if key else None}
    return out


def save_keys(changes):
    """changes: {provider: key} to save, {provider: ''} to remove the screen's key (the environment's applies again)."""
    if not isinstance(changes, dict) or not changes or set(changes) - set(NAMES):
        raise ValueError('AIの指定が不正です（claude・openai・gemini・openrouter）。')
    for name, value in changes.items():
        if not isinstance(value, str) or value and not KEY_PATTERN.match(value.strip()):
            raise ValueError(f'{NAMES[name]}のAPIキーの形式が不正です（空白を含まない10〜300文字）。')
    if _person.get() is None or _fund.get():
        raise ValueError('誰のキーかが分かりません。')
    with _keys_lock:
        data = _saved()
        for name, value in changes.items():
            if value.strip():
                data[name] = value.strip()
            else:
                data.pop(name, None)
        target = keys_file()
        target.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(target.parent, 0o700)
        tmp = target.with_name(target.name + '.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f)
        os.replace(tmp, target)
    return key_status()


TRY_SECONDS = 15
# How the keys of each company begin. OpenAI's begin like the others', so the order matters.
BEGINNINGS = ((router.NAME, ('sk-or-',)), ('claude', ('sk-ant-',)), ('openai', ('sk-',)), ('gemini', ('AIza', 'AQ.')))


def try_key(name, key):
    """Asks the company about the usual model with this key, which costs nothing. Raises ValueError for a key that is certainly wrong.

    Returns None when all is well, or in words what could not be made sure of: a key may be good although its company is out of reach.
    """
    if name not in KEYS or not isinstance(key, str) or not KEY_PATTERN.match(key.strip()):
        raise ValueError('APIキーの形が違います。前後の文字が欠けたり、ほかの文字が混ざったりしていないか、確かめてください。')
    key = key.strip()
    whose = next((k for k, starts in BEGINNINGS if key.startswith(starts)), name)
    if whose != name:
        raise ValueError(f'これは{NAMES[whose]}のAPIキーのようです。{LABELS[name]}のキーを貼り付けるか、前の画面で{NAMES[whose]}を選んでください。')
    try:
        if name == 'claude':
            import anthropic
            anthropic.Anthropic(api_key=key, timeout=TRY_SECONDS, max_retries=0).models.retrieve(MODELS[name])
        elif name == 'openai':
            import openai
            openai.OpenAI(api_key=key, timeout=TRY_SECONDS, max_retries=0).models.retrieve(MODELS[name])
        else:
            from google import genai
            from google.genai import types
            client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=TRY_SECONDS * 1000))
            client.models.get(model=MODELS[name])
    except Exception as exc:
        code = getattr(exc, 'code', None) if name == 'gemini' else getattr(exc, 'status_code', None)
        if code == 401 or 'API_KEY_INVALID' in str(exc):
            raise ValueError(f'{LABELS[name]}がこのAPIキーを受け付けませんでした。全体をコピーし直して、もう一度貼り付けてください。') from None
        logging.warning('a new key could not be tried: %s %s', name, type(exc).__name__)
        return explain(exc) or f'{LABELS[name]}につながりませんでした。'
    return None


def configured(name):
    """Whether this AI can be used for this person. The switch comes first: a key that is still there does not open what it has closed."""
    if name == inhouse.NAME:
        return inhouse.configured()
    return inhouse.allowed(name) and (bool(api_key(name)) or routed(name))


def available():
    return [name for name in (*KEYS, inhouse.NAME) if configured(name)]


def batched(name):
    """Whether this AI has a service for half the price that may take hours, for this person."""
    return name in KEYS and inhouse.allowed(name) and not routed(name)


def voiced(day=None):
    """The AIs whose service can speak, the usual one first."""
    day = day or time.strftime('%Y-%m-%d', time.gmtime())
    return [k for k in ('gemini', 'openai') if day < TTS_ENDS.get(TTS_MODELS[k], '9999')]


def speakers(day=None):
    """Those of them that can be used with the keys that are set. Through OpenRouter it is Gemini, which also takes the manner of each guide."""
    return [k for k in voiced(day) if configured(k) and (k == 'gemini' or not routed(k))]


def need(provider):
    if provider not in LABELS:
        raise ProviderError(f'未対応のAI: {provider}')
    if not inhouse.allowed(provider):
        raise ProviderError(f"{LABELS[provider]}は使えません。いまの設定は「{inhouse.MODES[inhouse.mode()]}」です。")
    if provider == inhouse.NAME and not configured(provider):
        raise ProviderError('部内の生成AIのサーバーが設定されていません。管理者が設定画面で入れてください。')
    if not configured(provider):
        raise ProviderError(f'{LABELS[provider]}のAPIキーが設定されていません。')


# What the calls really used. The services report it with each answer; nothing is estimated here.
_meter = contextvars.ContextVar('meter', default=None)


@contextlib.contextmanager
def metered(tell):
    """tell({'step', 'provider', 'model', 'input', 'cached', 'written', 'output'}) after every AI call inside that reported its tokens.

    input is all that was sent: cached of it was read at a discount, written of it was stored for that at a surcharge. output includes the thinking.
    """
    before = _meter.set(tell)
    try:
        yield
    finally:
        _meter.reset(before)


def meter():
    return _meter.get()


def note_usage(step, provider, model, usage, batch=False):
    tell = _meter.get()
    if not tell or not usage:
        return
    n = lambda source, name: getattr(source, name, None) or 0
    if provider == 'claude':
        cached, written = n(usage, 'cache_read_input_tokens'), n(usage, 'cache_creation_input_tokens')
        sent, out = n(usage, 'input_tokens') + cached + written, n(usage, 'output_tokens')
    elif provider == 'openai':
        details = getattr(usage, 'input_tokens_details', None)
        cached, written = n(details, 'cached_tokens'), n(details, 'cache_write_tokens')
        sent, out = n(usage, 'input_tokens'), n(usage, 'output_tokens')
    else:
        cached, written = n(usage, 'cached_content_token_count'), 0
        sent, out = n(usage, 'prompt_token_count'), n(usage, 'candidates_token_count') + n(usage, 'thoughts_token_count')
    tell({'step': step, 'provider': provider, 'model': model, 'input': sent, 'cached': cached, 'written': written, 'output': out, 'batch': batch})


class Repeated(str):
    """A text part that ends a beginning which is sent again soon: the system text and every part up to here stay the same.

    Claude and ChatGPT read such a beginning at a twentieth of the price when it is marked, and storing it costs a quarter more. Gemini,
    and ChatGPT before GPT-5.6, find it by themselves; the key only leads ChatGPT's requests to the same place.
    """

    def __new__(cls, text):
        self = super().__new__(cls, text)
        self.since = time.monotonic()
        return self

    def fresh(self):
        return time.monotonic() - self.since < CACHE_SECONDS


def encoded(path):
    return base64.standard_b64encode(Path(path).read_bytes()).decode()


def claude_request(system, parts, effort, model=None):
    content = [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': encoded(p)}} if isinstance(p, Path)
               else {'type': 'text', 'text': str(p), **({'cache_control': {'type': 'ephemeral'}} if isinstance(p, Repeated) and p.fresh() else {})} for p in parts]
    return {'model': model or MODELS['claude'], 'max_tokens': 32000, 'betas': ['server-side-fallback-2026-07-01'], 'fallbacks': 'default',
            'system': system, 'messages': [{'role': 'user', 'content': content}], 'output_config': {'effort': effort}}


def openai_input(parts, model=''):
    content = [{'type': 'input_image', 'image_url': 'data:image/png;base64,' + encoded(p), 'detail': 'high'} if isinstance(p, Path)
               else {'type': 'input_text', 'text': str(p), **({'prompt_cache_breakpoint': {'mode': 'explicit'}} if isinstance(p, Repeated) and p.fresh() and stores_when_marked(model) else {})} for p in parts]
    return [{'role': 'user', 'content': content}]


def openai_cache(system, parts, model):
    """How the input is stored. From GPT-5.6 on storing costs extra and is done unasked, so only what is marked is stored."""
    kept = next((p for p in parts if isinstance(p, Repeated)), None)
    out = {} if kept is None else {'prompt_cache_key': hashlib.sha256((system + kept).encode()).hexdigest()[:32]}
    return {**out, 'prompt_cache_options': {'mode': 'explicit'}} if stores_when_marked(model) else out


def stores_when_marked(model):
    version = re.match(r'gpt-(\d+)(?:\.(\d+))?', model)
    return bool(version) and (int(version[1]), int(version[2] or 0)) >= (5, 6)


def gemini_input(parts):
    from google.genai import types
    return [types.Part.from_bytes(data=p.read_bytes(), mime_type='image/png') if isinstance(p, Path) else types.Part.from_text(text=p) for p in parts]


def claude_finished(message):
    if message.stop_reason == 'refusal':
        raise ProviderError('Claudeが応答を辞退しました。')
    if message.stop_reason == 'max_tokens':
        raise ProviderError('Claudeの出力が上限で切れました。')
    if message.stop_reason != 'end_turn':
        raise ProviderError('Claudeの応答が完了しませんでした。')


# Cheaper answers that may take long: the batches.Patience of the work under way.
_patience = contextvars.ContextVar('patience', default=None)


@contextlib.contextmanager
def patient(patience):
    before = _patience.set(patience)
    try:
        yield
    finally:
        _patience.reset(before)


# Half the price for the same answer at once, but slower and refused when the service is busy. Claude has nothing like it.
FLEX = ('openai', 'gemini')
FLEX_LEAST, FLEX_MOST, FLEX_USUAL = 60, 900, 120  # seconds: worth trying, the longest wait, and what an ordinary call takes


class Spare:
    """Time that may be spent on slower answers. waited: how much of it was."""

    def __init__(self, until):
        self.until, self.waited = until or 0, 0

    def left(self):
        return min(FLEX_MOST, self.until - time.time())


_spare = contextvars.ContextVar('spare', default=None)


@contextlib.contextmanager
def unhurried(spare):
    before = _spare.set(spare)
    try:
        yield
    finally:
        _spare.reset(before)


def request_of(provider, system, parts, schema, name, effort, model):
    """The arguments of the provider's call for an answer in the shape of schema."""
    if provider == 'claude':
        request = claude_request(system, parts, effort, model)
        request['output_config']['format'] = {'type': 'json_schema', 'schema': schema}
        return request
    if provider == 'openai':
        return {'model': model, 'instructions': system, 'input': openai_input(parts, model), **openai_cache(system, parts, model), **({} if effort == 'medium' else {'reasoning': {'effort': effort}}),
                'text': {'format': {'type': 'json_schema', 'name': name, 'schema': schema, 'strict': True}}}
    from google.genai import types
    return {'model': model, 'contents': gemini_input(parts), 'config': types.GenerateContentConfig(
        system_instruction=system, response_mime_type='application/json', response_json_schema=schema,
        **({} if effort == 'medium' else {'thinking_config': types.ThinkingConfig(thinking_level=effort)}))}


def call_now(provider, request, flex=None):
    """flex: seconds the slower service may take."""
    if provider == 'claude':
        import anthropic
        with anthropic.Anthropic(api_key=api_key('claude')).beta.messages.stream(**request) as stream:
            return stream.get_final_message()
    if provider == 'openai':
        import openai
        if flex:
            return openai.OpenAI(api_key=api_key('openai'), timeout=flex, max_retries=0).responses.create(**request, service_tier='flex')
        return openai.OpenAI(api_key=api_key('openai')).responses.create(**request)
    from google import genai
    if flex:
        from google.genai import types
        request = {**request, 'config': request['config'].model_copy(update={'service_tier': types.ServiceTier.FLEX, 'http_options': types.HttpOptions(timeout=int(flex * 1000))})}
    client = genai.Client(api_key=api_key('gemini'))  # kept in a name: the SDK closes a client that nobody holds
    return client.models.generate_content(**request)


def at_half(provider, answer):
    """Was the slower service really used? The answer says which one was."""
    tier = getattr(answer, 'service_tier', None) if provider == 'openai' else getattr(answer.usage_metadata, 'service_tier', None) or 'flex'
    return str(getattr(tier, 'value', tier)).lower() == 'flex'


def read_json(provider, answer, name, model, batch=False):
    """(dict, model) of a finished answer."""
    if provider == 'claude':
        note_usage(name, provider, answer.model, answer.usage, batch)
        claude_finished(answer)
        return json.loads(''.join(b.text for b in answer.content if b.type == 'text')), answer.model
    if provider == 'openai':
        note_usage(name, provider, answer.model, answer.usage, batch)
        if answer.status != 'completed' or not answer.output_text:
            raise ProviderError('ChatGPTの応答が完了しませんでした。')
        return json.loads(answer.output_text), answer.model
    note_usage(name, provider, model, answer.usage_metadata, batch)
    if not answer.text:
        raise ProviderError('Geminiの応答が空でした。')
    return json.loads(answer.text), model


def ask_router(provider, system, parts, effort, model, name, schema=None, flex=None):
    """Yield the answer that comes through OpenRouter piece by piece. An answer that did not finish raises at the end."""
    def done(usage, ended, tier):
        tell = _meter.get()
        if tell and usage:
            details = usage.prompt_tokens_details
            tell({'step': name, 'provider': provider, 'model': model, 'input': usage.prompt_tokens, 'cached': getattr(details, 'cached_tokens', None) or 0, 'written': getattr(details, 'cache_write_tokens', None) or 0,
                  'output': usage.completion_tokens, 'batch': tier == 'flex', 'usd': getattr(usage, 'cost', None)})  # what OpenRouter really took
        if ended != 'stop':
            raise ProviderError(LABELS[provider] + {'content_filter': 'が応答を辞退しました。', 'length': 'の出力が上限で切れました。'}.get(ended, 'の応答が完了しませんでした。'))
    listed = [('image', encoded(p)) if isinstance(p, Path) else ('repeated' if isinstance(p, Repeated) and p.fresh() else 'text', str(p)) for p in parts]
    yield from router.stream(api_key(router.NAME), router.request_of(provider, system, listed, effort, model, schema, name), done, flex)


def note_inhouse(step, model):
    """What to do with the tokens that the organisation's own server reports. They cost nobody a fee."""
    def done(usage):
        tell = _meter.get()
        if tell and usage:
            tell({'step': step, 'provider': inhouse.NAME, 'model': model, 'input': usage.prompt_tokens or 0, 'cached': 0, 'written': 0, 'output': usage.completion_tokens or 0, 'batch': False, 'usd': 0})
    return done


def generate_json(provider, system, parts, schema, name='briefing', effort='medium', model=None):
    """(dict that matches schema, model), using the provider's structured-output mode. model: another one than usual.

    Inside patient() the batch service is asked first. batches.Late comes out when it had no answer at all in time:
    the data has grown old by then, and the caller begins again.
    """
    need(provider)
    model, patience = model or usual(provider), _patience.get()
    if provider == inhouse.NAME:
        return inhouse.ask(system, parts, schema, name, note_inhouse(name, model), model=model), model
    if patience and not routed(provider) and patience.open():
        request = request_of(provider, system, [str(p) if isinstance(p, Repeated) else p for p in parts], schema, name, effort, model)  # a marked beginning would be forgotten before it is read
        try:
            answer = batches.ask(provider, api_key(provider), {k: v for k, v in request.items() if k not in ('betas', 'fallbacks')}, patience)
            return read_json(provider, answer, name, model, batch=True)
        except batches.Late:
            if not patience.answered:
                raise
        except Exception as exc:  # refused, or something the batch service cannot do: the ordinary call can
            logging.warning('batch failed, asking in the ordinary way: %s %s', type(exc).__name__, exc if isinstance(exc, RuntimeError) else '')
    request, spare = None if routed(provider) else request_of(provider, system, parts, schema, name, effort, model), _spare.get()

    def through_router(flex=None):
        return json.loads(''.join(ask_router(provider, system, parts, effort, model, name, schema, flex))), model
    if spare and provider in FLEX and spare.left() >= FLEX_LEAST:
        began = time.time()
        try:
            if request is None:
                return through_router(spare.left())
            answer = call_now(provider, request, flex=spare.left())
            return read_json(provider, answer, name, model, batch=at_half(provider, answer))
        except Exception as exc:  # busy, too slow, or a model without it
            logging.warning('flex failed, asking in the ordinary way: %s', type(exc).__name__)
        finally:
            spare.waited += max(0, time.time() - began - FLEX_USUAL)
    return through_router() if request is None else read_json(provider, call_now(provider, request), name, model)


def stream_text(provider, system, parts, effort='medium', name='answer'):
    """Yield the answer piece by piece. An answer that did not finish raises at the end."""
    need(provider)
    if provider == inhouse.NAME:
        model = usual(provider)
        yield from inhouse.stream(system, parts, note_inhouse(name, model), model=model)
    elif routed(provider):
        yield from ask_router(provider, system, parts, effort, MODELS[provider], name)
    elif provider == 'claude':
        import anthropic
        with anthropic.Anthropic(api_key=api_key('claude')).beta.messages.stream(**claude_request(system, parts, effort)) as stream:
            yield from stream.text_stream
            message = stream.get_final_message()
            note_usage(name, provider, message.model, message.usage)
            claude_finished(message)
    elif provider == 'openai':
        import openai
        done = False
        for event in openai.OpenAI(api_key=api_key('openai')).responses.create(model=MODELS['openai'], instructions=system, input=openai_input(parts), stream=True):
            if event.type == 'response.output_text.delta':
                yield event.delta
            if event.type == 'response.completed':
                done = True
                note_usage(name, provider, event.response.model, event.response.usage)
        if not done:
            raise ProviderError('ChatGPTの応答が完了しませんでした。')
    else:
        from google import genai
        from google.genai import types
        client, some, usage = genai.Client(api_key=api_key('gemini')), False, None
        for chunk in client.models.generate_content_stream(model=MODELS['gemini'], contents=gemini_input(parts),
                                                           config=types.GenerateContentConfig(system_instruction=system)):
            usage = chunk.usage_metadata or usage  # each piece carries the count so far
            if chunk.text:
                some = True
                yield chunk.text
        note_usage(name, provider, MODELS['gemini'], usage)
        if not some:
            raise ProviderError('Geminiの応答が空でした。')


def wav_bytes(pcm, rate, channels=1, width=2):
    out = io.BytesIO()
    with wave.open(out, 'wb') as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


CLOCK_DIGITS = {'マル': 0, 'ヒト': 1, 'フタ': 2, 'サン': 3, 'ヨン': 4, 'ゴウ': 5, 'ゴ': 5, 'ロク': 6, 'ナナ': 7, 'ハチ': 8, 'キュウ': 9}
CLOCK = re.compile('(?:' + '|'.join(CLOCK_DIGITS) + '){4}')  # a time of day as speech.clock writes it


def clocks(text):
    """What is said to the voice about the times in this text, each digit apart: some were run together, or read as an ordinary figure."""
    listed = []
    for time in dict.fromkeys(CLOCK.findall(text)):
        said = re.findall('|'.join(CLOCK_DIGITS), time)
        hour, minute = (''.join(str(CLOCK_DIGITS[d]) for d in half) for half in (said[:2], said[2:]))
        if int(hour) <= 24 and int(minute) < 60:
            listed.append(f"「{time}」は{hour}:{minute}で、「{'・'.join(said)}」の{len(said)}つの数字")
    return 'この文章に出る時刻は、次のとおりです。' + '、'.join(listed) + 'です。どれも数字を4つとも、この順に読んでください。' if listed else ''


def speak(provider, text, guide='hiyori'):
    """Return WAV bytes of synthetic speech for text, in the voice and manner of this guide."""
    need(provider)
    voice, instructions = guides.VOICES[guide][provider], TTS_INSTRUCTIONS.format(manner=guides.MANNERS[guide]) + clocks(text)
    if routed(provider):
        pcm, rate = router.speak(api_key(router.NAME), provider, TTS_MODELS[provider], text, voice, instructions)
        if not pcm:
            raise ProviderError(f'{LABELS[provider]}が音声を返しませんでした。もう一度お試しください。')
        if tell := _meter.get():  # nothing is reported with the sound, so the tokens are worked out: 25 for a second of it
            tell({'step': 'speech', 'provider': provider, 'model': TTS_MODELS[provider], 'input': len(text) + len(instructions), 'cached': 0, 'written': 0, 'output': round(len(pcm) / 2 / rate * 25)})
        return wav_bytes(pcm, rate)
    if provider == 'openai':
        import openai
        response = openai.OpenAI(api_key=api_key('openai')).audio.speech.create(
            model=TTS_MODELS['openai'], voice=voice, input=text,
            instructions=instructions, response_format='wav')
        raw, tell = response.read(), _meter.get()
        if tell:  # no tokens are reported; it is paid by the length, 24,000 samples of two bytes a second
            tell({'step': 'speech', 'provider': provider, 'model': TTS_MODELS['openai'], 'input': 0, 'cached': 0, 'written': 0, 'output': 0, 'seconds': max(0, len(raw) - 44) / 48000})
        return raw
    if provider == 'gemini':
        from google import genai
        from google.genai import types
        # Speech exists only in v1beta (v1 refuses speechConfig). The model reads the text aloud word for word, so the manner goes beside it.
        # One request a scene soon meets the limit per minute, so wait up to about two minutes before giving up.
        client = genai.Client(api_key=api_key('gemini'), http_options=types.HttpOptions(
            api_version='v1beta', retry_options=types.HttpRetryOptions(attempts=5, initial_delay=RETRY_SECONDS, max_delay=60)))
        response = client.models.generate_content(
            model=TTS_MODELS['gemini'], contents=[types.Content(role='user', parts=[types.Part(text=text, speech_metadata=types.SpeechMetadata(style=instructions))])],
            config=types.GenerateContentConfig(
                response_modalities=['AUDIO'], seed=TTS_SEED,
                speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)))))
        note_usage('speech', provider, TTS_MODELS['gemini'], response.usage_metadata)
        content = response.candidates[0].content if response.candidates else None
        part = next((p.inline_data for p in (content and content.parts) or [] if p.inline_data and p.inline_data.data), None)
        if not part:
            raise ProviderError('Geminiが音声を返しませんでした。もう一度お試しください。')
        if part.data[:4] == b'RIFF':
            return part.data
        rate = 24000
        for token in (part.mime_type or '').split(';'):
            if token.strip().startswith('rate='):
                rate = int(token.split('=')[1])
        return wav_bytes(part.data, rate)  # older models return bare 16-bit mono PCM
    raise ProviderError(f'未対応の音声AI: {provider}')
