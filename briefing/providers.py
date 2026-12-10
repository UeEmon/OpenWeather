"""Claude / ChatGPT (OpenAI) / Gemini behind one small interface.

Each step of the pipeline (script writing, fact check, speech) picks a provider
by name, so the operator can combine them per purpose. Model IDs are settings:
change them in the environment when a provider retires or renames a model.
"""
import io
import json
import os
import wave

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


def configured(name):
    return any(os.environ.get(k) for k in KEYS.get(name, ()))


def available():
    return [name for name in KEYS if configured(name)]


def generate_json(provider, system, user, schema, name='briefing'):
    """Return a dict that matches schema, using the provider's structured-output mode."""
    if not configured(provider):
        raise ProviderError(f'{LABELS.get(provider, provider)}のAPIキーが設定されていません。')
    if provider == 'claude':
        import anthropic
        response = anthropic.Anthropic().beta.messages.create(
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
        response = openai.OpenAI().responses.create(
            model=MODELS['openai'], instructions=system, input=user,
            text={'format': {'type': 'json_schema', 'name': name, 'schema': schema, 'strict': True}})
        if response.status != 'completed' or not response.output_text:
            raise ProviderError('ChatGPTの応答が完了しませんでした。')
        return json.loads(response.output_text), response.model
    if provider == 'gemini':
        from google import genai
        from google.genai import types
        response = genai.Client().models.generate_content(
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
        response = openai.OpenAI().audio.speech.create(
            model=TTS_MODELS['openai'], voice=TTS_VOICES['openai'], input=text,
            instructions=TTS_INSTRUCTIONS, response_format='wav')
        return response.read()
    if provider == 'gemini':
        from google import genai
        from google.genai import types
        response = genai.Client().models.generate_content(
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
