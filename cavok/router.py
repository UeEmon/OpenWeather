"""OpenRouter: one account that reaches Claude, ChatGPT and Gemini, for people who do not want to sign up with each company.

A person connects it by allowing it on OpenRouter's own screen (OAuth with PKCE), which gives CAVOK a key; nothing is pasted.
providers.py goes this way for an AI whose own key the person has not entered. Every request asks for companies that do not
collect what is sent. The slower service for half the price (flex) works here too, but not the batches: OpenRouter's take no
pictures from inside a request, and the charts are sent that way (seen in its documentation on 2026-12-26).
"""
import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

NAME = 'openrouter'
LABEL = 'OpenRouter'
LASTS = 600  # seconds from the button to the answer; OpenRouter's code is good for as long
COMPANIES = {'claude': 'anthropic', 'openai': 'openai', 'gemini': 'google'}
PROVIDER = {'data_collection': 'deny'}


class Failed(RuntimeError):
    """What OpenRouter or a company behind it answered instead. code: the HTTP status, or None without a connection."""

    def __init__(self, code, told=''):
        super().__init__(f'OpenRouter {code}: {told}')
        self.code = code


def address():
    return os.environ.get('OPENROUTER_URL', '').rstrip('/') or 'https://openrouter.ai'


def model_id(provider, model):
    """claude-opus-5-6 is anthropic/claude-opus-5.6 there; the others keep their names."""
    return f"{COMPANIES[provider]}/{re.sub(r'(?<=-)(\d+)-(\d+)$', r'\1.\2', model) if provider == 'claude' else model}"


# ---- connecting ----
_asked, _lock = {}, threading.Lock()  # {person: (verifier, when)}


def begin(person, site):
    """The address of OpenRouter's screen. It leads back to /welcome of this site with a code.

    The code is worth nothing without the verifier, which stays here with the person: somebody else's code cannot be slipped in.
    """
    verifier, now = secrets.token_urlsafe(48), time.time()
    with _lock:
        for each in [p for p, (_, at) in _asked.items() if at < now - LASTS]:
            del _asked[each]
        _asked[person] = (verifier, now)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    return address() + '/auth?' + urllib.parse.urlencode({'callback_url': site + '/welcome', 'code_challenge': challenge, 'code_challenge_method': 'S256', 'key_label': 'CAVOK'})


def finish(person, code):
    """The key for the code that OpenRouter sent the person back with."""
    with _lock:
        verifier, at = _asked.pop(person, (None, 0))
    if not verifier or at < time.time() - LASTS or not isinstance(code, str) or not 0 < len(code) <= 1000:
        raise ValueError('OpenRouterとの接続の期限が切れました。もう一度「OpenRouterにつなぐ」を押してください。')
    try:
        key = ask('/api/v1/auth/keys', {'code': code, 'code_verifier': verifier, 'code_challenge_method': 'S256'}).get('key')
    except Failed as exc:
        if exc.code and exc.code < 500:
            raise ValueError('OpenRouterが接続を受け付けませんでした。もう一度「OpenRouterにつなぐ」を押してください。') from None
        raise ValueError('OpenRouterにつながりませんでした。少し待ってから、もう一度お試しください。') from None
    if not isinstance(key, str) or not key:
        raise ValueError('OpenRouterからキーが届きませんでした。もう一度お試しください。')
    return key


def unpaid(key):
    """Whether nobody has paid into the account yet, or None when that cannot be told."""
    try:
        told = ask('/api/v1/key', key=key).get('data')
        return told.get('is_free_tier') if isinstance(told, dict) else None
    except Failed:
        return None


def ask(path, body=None, key=None):
    request = urllib.request.Request(address() + path, None if body is None else json.dumps(body).encode(), {'Content-Type': 'application/json', 'User-Agent': 'CAVOK', **({'Authorization': f'Bearer {key}'} if key else {})})
    try:
        with urllib.request.urlopen(request, timeout=15) as answer:
            found = json.loads(answer.read(200000))
    except urllib.error.HTTPError as exc:
        raise Failed(exc.code) from None
    except (OSError, ValueError):
        raise Failed(None) from None
    return found if isinstance(found, dict) else {}


# ---- asking the AIs ----
def client(key, flex=None):
    import openai
    return openai.OpenAI(api_key=key, base_url=address() + '/api/v1', **({'timeout': flex, 'max_retries': 0} if flex else {'max_retries': 4}), default_headers={'X-OpenRouter-Title': 'CAVOK'})


def request_of(provider, system, parts, effort, model, schema=None, name='answer'):
    """parts: ('image', base64 of a PNG), ('text', text) or ('repeated', text) for the end of a beginning that is sent again soon."""
    def part(kind, value):
        if kind == 'image':
            return {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + value, 'detail': 'high'}}
        return {'type': 'text', 'text': value, **({'cache_control': {'type': 'ephemeral'}} if kind == 'repeated' else {})}
    more = {'provider': {**PROVIDER, 'require_parameters': bool(schema)}}  # otherwise a company that cannot keep to the shape might be chosen
    if provider == 'claude' or effort != 'medium':
        more['reasoning'] = {'effort': effort}
    return {'model': model_id(provider, model), 'stream': True, 'stream_options': {'include_usage': True}, 'extra_body': more,
            'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': [part(*p) for p in parts]}],
            **({'max_tokens': 32000} if provider == 'claude' else {}),
            **({'response_format': {'type': 'json_schema', 'json_schema': {'name': name, 'schema': schema, 'strict': True}}} if schema else {})}


def stream(key, request, done, flex=None):
    """Yield the text piece by piece, then done(usage, why it ended, which service answered). Raises Failed.

    flex: seconds the slower service may take. OpenRouter refuses when it is busy instead of asking a dearer one.
    """
    import openai
    ended, usage, tier, until = None, None, None, time.time() + (flex or 0)
    try:
        for chunk in client(key, flex).chat.completions.create(**request, **({'service_tier': 'flex'} if flex else {})):
            if flex and time.time() > until:  # the time limit of the client only counts the silence between two pieces
                raise Failed(None, 'too slow')
            usage, tier = chunk.usage or usage, getattr(chunk, 'service_tier', None) or tier
            for choice in chunk.choices:
                ended = choice.finish_reason or ended
                if choice.delta.content:
                    yield choice.delta.content
    except openai.OpenAIError as exc:
        code = getattr(exc, 'status_code', None) or getattr(exc, 'code', None)
        raise Failed(int(code) if str(code).isdigit() else None if isinstance(exc, openai.APIConnectionError) else 502, str(exc)) from exc
    done(usage, ended, tier)


def speak(key, provider, model, text, voice, instructions):
    """(PCM of 16 bits and one channel, its rate)."""
    import openai
    try:
        answer = client(key).audio.speech.create(model=model_id(provider, model), voice=voice, input=text, instructions=instructions, response_format='pcm', extra_body={'provider': PROVIDER})
    except openai.OpenAIError as exc:
        raise Failed(getattr(exc, 'status_code', None), str(exc)) from exc
    rate = re.search(r'rate=(\d+)', answer.response.headers.get('Content-Type', ''))
    return answer.read(), int(rate[1]) if rate else 24000
