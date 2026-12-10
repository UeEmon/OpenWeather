"""Narration audio: VOICEVOX (local engine), ChatGPT or Gemini speech, or silence."""
import json
import os
import subprocess
import urllib.parse
import urllib.request
import wave

import providers

RATE = 24000
GAP_SECONDS = 0.7
VOICEVOX_URL = os.environ.get('VOICEVOX_URL', 'http://voicevox:50021')
VOICEVOX_SPEAKER = int(os.environ.get('VOICEVOX_SPEAKER', '13'))
SILENT_CHARS_PER_SECOND = 7.0


def voicevox(text):
    base = VOICEVOX_URL.rstrip('/')
    q = urllib.parse.urlencode({'text': text, 'speaker': VOICEVOX_SPEAKER})
    with urllib.request.urlopen(urllib.request.Request(f'{base}/audio_query?{q}', method='POST'), timeout=60) as r:
        query = json.loads(r.read())
    query['speedScale'] = 1.1
    req = urllib.request.Request(f'{base}/synthesis?speaker={VOICEVOX_SPEAKER}', data=json.dumps(query).encode(),
                                 headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()


def voicevox_credit():
    try:
        with urllib.request.urlopen(VOICEVOX_URL.rstrip('/') + '/speakers', timeout=10) as r:
            for speaker in json.loads(r.read()):
                if any(style['id'] == VOICEVOX_SPEAKER for style in speaker['styles']):
                    return f"VOICEVOX:{speaker['name']}"
    except (OSError, ValueError, KeyError):
        pass
    return 'VOICEVOX'


def to_pcm(audio):
    """Any audio file ffmpeg can read -> mono 16-bit PCM at RATE."""
    done = subprocess.run(['ffmpeg', '-v', 'error', '-i', 'pipe:0', '-ac', '1', '-ar', str(RATE), '-f', 's16le', 'pipe:1'],
                          input=audio, capture_output=True, timeout=120)
    if done.returncode or not done.stdout:
        raise RuntimeError('音声の変換に失敗しました: ' + done.stderr.decode(errors='replace')[-300:])
    return done.stdout


def synthesize(engine, text):
    if engine == 'none':
        seconds = max(3.0, len(text) / SILENT_CHARS_PER_SECOND)
        return b'\0\0' * int(seconds * RATE)
    if engine == 'voicevox':
        return to_pcm(voicevox(text))
    return to_pcm(providers.speak(engine, text))


def credit(engine):
    if engine == 'voicevox':
        return voicevox_credit()
    if engine in providers.LABELS:
        return f'音声: {providers.LABELS[engine]}によるAI合成音声'
    return '音声なし（字幕のみ）'


def narrate(engine, scenes, path, synth=synthesize):
    """Write one WAV for the whole video and return per-scene start/end seconds."""
    pcm, timeline, t = bytearray(), [], 0.0
    gap = b'\0\0' * int(GAP_SECONDS * RATE)
    for scene in scenes:
        audio = synth(engine, scene['narration'])
        start = t
        pcm += gap + audio + gap
        t = len(pcm) / 2 / RATE
        timeline.append({'start': round(start, 3), 'end': round(t, 3)})
    pcm += gap * 2
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(pcm))
    return timeline, len(pcm) / 2 / RATE
