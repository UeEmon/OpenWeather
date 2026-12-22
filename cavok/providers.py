"""Claude / ChatGPT (OpenAI) / Gemini behind one small interface.

Each step (analysis, fact check, questions, speech) picks a provider by name, so the operator can combine them per purpose.
Input is a list of parts: text, or the path of a PNG chart. Model IDs are settings:
change them in the environment when a provider retires or renames a model.
"""
import base64
import io
import json
import os
import re
import threading
import wave
from pathlib import Path

MODELS = {
    'claude': os.environ.get('CLAUDE_MODEL', 'claude-opus-5-6'),
    'openai': os.environ.get('OPENAI_MODEL', 'gpt-5.5'),
    'gemini': os.environ.get('GEMINI_MODEL', 'gemini-3.8-flash'),
}
TTS_MODELS = {
    'openai': os.environ.get('OPENAI_TTS_MODEL', 'gpt-4o-mini-tts'),
    'gemini': os.environ.get('GEMINI_TTS_MODEL', 'gemini-3.8-flash-tts'),
}
TTS_VOICES = {
    'openai': os.environ.get('OPENAI_TTS_VOICE', 'onyx'),
    'gemini': os.environ.get('GEMINI_TTS_VOICE', 'Charon'),
}
KEYS = {
    'claude': ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'),
    'openai': ('OPENAI_API_KEY',),
    'gemini': ('GEMINI_API_KEY', 'GOOGLE_API_KEY'),
}
LABELS = {'claude': 'Claude', 'openai': 'ChatGPT', 'gemini': 'Gemini'}
TTS_INSTRUCTIONS = '日本語の航空気象ブリーフィングを、落ち着いた明瞭な口調で、やや速めに読み上げてください。'


class ProviderError(RuntimeError):
    pass


# Keys entered on the settings screen. They live in the data volume (not in Git, not in the daily backup),
# readable only by the service user, and win over the environment. The API never returns a saved key.
_keys_lock = threading.Lock()
KEY_PATTERN = re.compile(r'^[\x21-\x7e]{10,300}$')


def keys_file():
    return Path(os.environ.get('CAVOK_DATA', '/data')) / 'settings/keys.json'


def _saved():
    try:
        data = json.loads(keys_file().read_text(encoding='utf-8'))
    except (FileNotFoundError, ValueError):
        return {}
    return {k: v for k, v in data.items() if k in KEYS and isinstance(v, str) and v} if isinstance(data, dict) else {}


def api_key(name):
    """The key to use: the one saved on the screen, else the environment."""
    saved = _saved().get(name)
    if saved:
        return saved
    return next((os.environ[k] for k in KEYS.get(name, ()) if os.environ.get(k)), None)


def key_status():
    """Where each AI's key comes from, with only its last 4 characters."""
    saved = _saved()
    out = {}
    for name in KEYS:
        key = api_key(name)
        out[name] = {'label': LABELS[name], 'set': bool(key), 'source': 'screen' if name in saved else ('env' if key else None),
                     'hint': ('…' + key[-4:]) if key else None}
    return out


def save_keys(changes):
    """changes: {provider: key} to save, {provider: ''} to remove the screen's key (the environment's applies again)."""
    if not isinstance(changes, dict) or not changes or set(changes) - set(KEYS):
        raise ValueError('AIの指定が不正です（claude・openai・gemini）。')
    for name, value in changes.items():
        if not isinstance(value, str) or value and not KEY_PATTERN.match(value.strip()):
            raise ValueError(f'{LABELS[name]}のAPIキーの形式が不正です（空白を含まない10〜300文字）。')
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


def configured(name):
    return bool(api_key(name))


def available():
    return [name for name in KEYS if configured(name)]


def need(provider):
    if provider not in KEYS:
        raise ProviderError(f'未対応のAI: {provider}')
    if not configured(provider):
        raise ProviderError(f'{LABELS[provider]}のAPIキーが設定されていません。')


def encoded(path):
    return base64.standard_b64encode(Path(path).read_bytes()).decode()


def claude_request(system, parts, effort):
    content = [{'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': encoded(p)}} if isinstance(p, Path)
               else {'type': 'text', 'text': p} for p in parts]
    return {'model': MODELS['claude'], 'max_tokens': 32000, 'betas': ['server-side-fallback-2026-07-01'], 'fallbacks': 'default',
            'system': system, 'messages': [{'role': 'user', 'content': content}], 'output_config': {'effort': effort}}


def openai_input(parts):
    content = [{'type': 'input_image', 'image_url': 'data:image/png;base64,' + encoded(p), 'detail': 'high'} if isinstance(p, Path)
               else {'type': 'input_text', 'text': p} for p in parts]
    return [{'role': 'user', 'content': content}]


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


def generate_json(provider, system, parts, schema, name='briefing', effort='medium'):
    """(dict that matches schema, model), using the provider's structured-output mode."""
    need(provider)
    if provider == 'claude':
        import anthropic
        request = claude_request(system, parts, effort)
        request['output_config']['format'] = {'type': 'json_schema', 'schema': schema}
        with anthropic.Anthropic(api_key=api_key('claude')).beta.messages.stream(**request) as stream:
            message = stream.get_final_message()
        claude_finished(message)
        return json.loads(''.join(b.text for b in message.content if b.type == 'text')), message.model
    if provider == 'openai':
        import openai
        response = openai.OpenAI(api_key=api_key('openai')).responses.create(
            model=MODELS['openai'], instructions=system, input=openai_input(parts),
            text={'format': {'type': 'json_schema', 'name': name, 'schema': schema, 'strict': True}})
        if response.status != 'completed' or not response.output_text:
            raise ProviderError('ChatGPTの応答が完了しませんでした。')
        return json.loads(response.output_text), response.model
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=api_key('gemini'))  # kept in a name: the SDK closes a client that nobody holds
    response = client.models.generate_content(
        model=MODELS['gemini'], contents=gemini_input(parts),
        config=types.GenerateContentConfig(system_instruction=system, response_mime_type='application/json', response_json_schema=schema))
    if not response.text:
        raise ProviderError('Geminiの応答が空でした。')
    return json.loads(response.text), MODELS['gemini']


def stream_text(provider, system, parts, effort='medium'):
    """Yield the answer piece by piece. An answer that did not finish raises at the end."""
    need(provider)
    if provider == 'claude':
        import anthropic
        with anthropic.Anthropic(api_key=api_key('claude')).beta.messages.stream(**claude_request(system, parts, effort)) as stream:
            yield from stream.text_stream
            claude_finished(stream.get_final_message())
    elif provider == 'openai':
        import openai
        done = False
        for event in openai.OpenAI(api_key=api_key('openai')).responses.create(model=MODELS['openai'], instructions=system, input=openai_input(parts), stream=True):
            if event.type == 'response.output_text.delta':
                yield event.delta
            done = done or event.type == 'response.completed'
        if not done:
            raise ProviderError('ChatGPTの応答が完了しませんでした。')
    else:
        from google import genai
        from google.genai import types
        client, some = genai.Client(api_key=api_key('gemini')), False
        for chunk in client.models.generate_content_stream(model=MODELS['gemini'], contents=gemini_input(parts),
                                                           config=types.GenerateContentConfig(system_instruction=system)):
            if chunk.text:
                some = True
                yield chunk.text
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


def speak(provider, text):
    """Return WAV bytes of synthetic speech for text."""
    need(provider)
    if provider == 'openai':
        import openai
        response = openai.OpenAI(api_key=api_key('openai')).audio.speech.create(
            model=TTS_MODELS['openai'], voice=TTS_VOICES['openai'], input=text,
            instructions=TTS_INSTRUCTIONS, response_format='wav')
        return response.read()
    if provider == 'gemini':
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=api_key('gemini'))
        response = client.models.generate_content(
            model=TTS_MODELS['gemini'], contents=TTS_INSTRUCTIONS + '\n\n' + text,
            config=types.GenerateContentConfig(
                response_modalities=['AUDIO'],
                speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=TTS_VOICES['gemini'])))))
        part = response.candidates[0].content.parts[0].inline_data
        rate = 24000
        for token in (part.mime_type or '').split(';'):
            if token.strip().startswith('rate='):
                rate = int(token.split('=')[1])
        return wav_bytes(part.data, rate)  # Gemini returns 16-bit mono PCM
    raise ProviderError(f'未対応の音声AI: {provider}')
