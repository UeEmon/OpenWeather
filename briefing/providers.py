"""Claude / ChatGPT (OpenAI) / Gemini behind one small interface.

Each step of the pipeline (script writing, fact check, speech) picks a provider
by name, so the operator can combine them per purpose. Model IDs are settings:
change them in the environment when a provider retires or renames a model.
"""
import io
import json
import os
import re
import threading
import wave
from pathlib import Path

MODELS = {
    'claude': os.environ.get('CLAUDE_MODEL', 'claude-opus-5-5'),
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


# Keys entered on the /briefing/ screen. They live in the briefing volume (not in Git, not in the daily backup),
# readable only by the service user, and win over the environment. The API never returns a saved key.
_keys_lock = threading.Lock()
KEY_PATTERN = re.compile(r'^[\x21-\x7e]{10,300}$')


def keys_file():
    return Path(os.environ.get('BRIEFING_KEYS_FILE', '/data/settings/keys.json'))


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


def generate_json(provider, system, user, schema, name='briefing'):
    """Return a dict that matches schema, using the provider's structured-output mode."""
    if not configured(provider):
        raise ProviderError(f'{LABELS.get(provider, provider)}のAPIキーが設定されていません。')
    if provider == 'claude':
        import anthropic
        response = anthropic.Anthropic(api_key=api_key('claude')).beta.messages.create(
            model=MODELS['claude'], max_tokens=16000,
            betas=['server-side-fallback-2026-07-01'], fallbacks='default',
            output_config={'effort': 'medium', 'format': {'type': 'json_schema', 'schema': schema}},
            system=system, messages=[{'role': 'user', 'content': user}])
        if response.stop_reason == 'refusal':
            raise ProviderError('Claudeが応答を辞退しました。')
        if response.stop_reason == 'max_tokens':
            raise ProviderError('Claudeの出力が上限で切れました。')
        text = next(b.text for b in response.content if b.type == 'text')
        return json.loads(text), response.model
    if provider == 'openai':
        import openai
        response = openai.OpenAI(api_key=api_key('openai')).responses.create(
            model=MODELS['openai'], instructions=system, input=user,
            text={'format': {'type': 'json_schema', 'name': name, 'schema': schema, 'strict': True}})
        if response.status != 'completed' or not response.output_text:
            raise ProviderError('ChatGPTの応答が完了しませんでした。')
        return json.loads(response.output_text), response.model
    if provider == 'gemini':
        from google import genai
        from google.genai import types
        response = genai.Client(api_key=api_key('gemini')).models.generate_content(
            model=MODELS['gemini'], contents=user,
            config=types.GenerateContentConfig(system_instruction=system, response_mime_type='application/json',
                                               response_json_schema=schema))
        if not response.text:
            raise ProviderError('Geminiの応答が空でした。')
        return json.loads(response.text), MODELS['gemini']
    raise ProviderError(f'未対応のAI: {provider}')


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
    if not configured(provider):
        raise ProviderError(f'{LABELS.get(provider, provider)}のAPIキーが設定されていません。')
    if provider == 'openai':
        import openai
        response = openai.OpenAI(api_key=api_key('openai')).audio.speech.create(
            model=TTS_MODELS['openai'], voice=TTS_VOICES['openai'], input=text,
            instructions=TTS_INSTRUCTIONS, response_format='wav')
        return response.read()
    if provider == 'gemini':
        from google import genai
        from google.genai import types
        response = genai.Client(api_key=api_key('gemini')).models.generate_content(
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
