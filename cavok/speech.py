"""Narration audio from the Gemini or ChatGPT (OpenAI) speech APIs, or silence (captions only)."""
import hashlib
import re
import shutil
import subprocess
import wave

from . import providers

RATE = 24000
GAP_SECONDS = 0.7
SILENT_CHARS_PER_SECOND = 7.0


READINGS = [('SIGMET', 'シグメット'), ('METAR', 'メター'), ('TAF', 'タフ'), ('BECMG', 'ビカミング'), ('TEMPO', 'テンポ'), ('kt/1,000ft', 'ノット毎千フィート'),
            ('hPa', 'ヘクトパスカル'), ('℃', '度'), ('〜', 'から')]


def spoken(text):
    """How the abbreviations on the screen are read aloud."""
    for written, read in READINGS:
        text = text.replace(written, read)
    text = re.sub(r'(?<=\d)\s?kt\b', 'ノット', re.sub(r'(?<=\d)\s?ft\b', 'フィート', re.sub(r'\bJST\b', '', text)))
    return re.sub(r'(\d{1,2})/(\d{1,2}) (\d{1,2}):(\d{2})', lambda m: f'{int(m[1])}月{int(m[2])}日{int(m[3])}時' + (f'{int(m[4])}分' if m[4] != '00' else ''), text)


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
    return to_pcm(providers.speak(engine, spoken(text)))


def keeping(folder, synth=synthesize):
    """synth that keeps finished speech in the folder, so another try after a limit asks only for the rest."""
    def speak(engine, text):
        if engine == 'none':
            return synth(engine, text)
        chosen = (engine, providers.TTS_MODELS.get(engine), providers.TTS_VOICES.get(engine), text)
        kept = folder / (hashlib.sha256(repr(chosen).encode()).hexdigest()[:32] + '.pcm')
        if not kept.exists():
            folder.mkdir(exist_ok=True)
            part = kept.with_suffix('.part')
            part.write_bytes(synth(engine, text))
            part.replace(kept)
        return kept.read_bytes()
    return speak


def forget(folder):
    shutil.rmtree(folder, ignore_errors=True)


def credit(engine):
    if engine in providers.LABELS:
        return f'音声: {providers.LABELS[engine]}によるAI合成音声'
    return '音声なし（字幕のみ）'


def narrate(engine, scenes, path, synth=synthesize, progress=lambda n: None):
    """Write one WAV for the whole video and return per-scene start/end seconds."""
    pcm, timeline, t = bytearray(), [], 0.0
    gap = b'\0\0' * int(GAP_SECONDS * RATE)
    for n, scene in enumerate(scenes, 1):
        audio = synth(engine, scene['narration'])
        start = t
        pcm += gap + audio + gap
        t = len(pcm) / 2 / RATE
        timeline.append({'start': round(start, 3), 'end': round(t, 3)})
        progress(n)
    pcm += gap * 2
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(pcm))
    return timeline, len(pcm) / 2 / RATE
