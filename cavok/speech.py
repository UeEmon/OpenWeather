"""Narration audio from the Gemini or ChatGPT (OpenAI) speech APIs, or silence (captions only)."""
import array
import hashlib
import re
import shutil
import subprocess
import wave

from . import providers, spots

RATE = 24000
SILENT_CHARS_PER_SECOND = 7.0
LEAD, PAUSE = b'\0\0' * int(0.3 * RATE), b'\0\0' * int(0.9 * RATE)  # before and after each chapter


READINGS = [('SIGMET', 'シグメット'), ('METAR', 'メター'), ('TAF', 'タフ'), ('BECMG', 'ビカミング'), ('TEMPO', 'テンポ'), ('kt/1,000ft', 'ノット毎千フィート'),
            ('hPa', 'ヘクトパスカル'), ('℃', '度'), ('〜', 'から')]


def clock(hour, minute):
    return f'{int(hour)}時' + (f'{int(minute)}分' if minute != '00' else '')


TENS = ('', 'じゅう', 'にじゅう', 'さんじゅう', 'よんじゅう', 'ごじゅう', 'ろくじゅう', 'ななじゅう', 'はちじゅう', 'きゅうじゅう')
ONES = ('', 'いち', 'に', 'さん', 'よん', 'ご', 'ろく', 'なな', 'はち', 'きゅう')


def bearing(digits):
    """A wind direction in words: 010 -> まるじゅう, 130 -> 130, and 0 -> 360."""
    n = int(digits) % 360 or 360
    return str(n) if n >= 100 else 'まる' + ('' if n >= 10 else 'まる') + TENS[n // 10] + ONES[n % 10]


# A figure is a wind direction when it carries °, has three digits from 0, or follows 風向. Latitudes such as 北緯35° or 35°N are not.
DIRECTION = re.compile(r'(?<![\d.,/緯経-])(?:(\d{1,3}) ?°(?! ?[NSEWC\d])|(\d{1,3}) ?°(?=\d+(?:kt|ノット))|(0\d\d) ?度|(?<=風向)(\d{1,3}) ?度|(?<=風向[はがを])(\d{1,3}) ?度)')
FIRST_OF_TWO = re.compile(r'(?<![\d.,/緯経-])(\d{3})°?(?=(?:〜|から|-)\d{3} ?[°度])')


def spoken(text):
    """How the abbreviations on the screen are read aloud."""
    text = FIRST_OF_TWO.sub(lambda m: bearing(m[1]) + '度', text)
    text = DIRECTION.sub(lambda m: bearing(next(filter(None, m.groups()))) + '度', text)
    for written, read in READINGS:
        text = text.replace(written, read)
    text = re.sub(r'(?<![A-Za-z])(FL ?\d{2,3})/(?=(?:FL ?)?\d{2,3}(?!\d))', r'\1から', text)
    text = re.sub(r'(?:フライトレベル ?)?(?<![A-Za-z])FL ?(?=\d)', 'フライトレベル', text)
    text = re.sub(r'(\d+)/(\d+)地点', r'\2地点のうち\1地点', text)
    text = re.sub(r'(?<=日)(\d{1,2}):(\d{2})|(?<![\d/:日 ])(\d{1,2}):(\d{2})', lambda m: clock(m[1] or m[3], m[2] or m[4]), text)
    text = re.sub(r'(?<![\d.])-(?=\d)', 'マイナス', text)
    for unit, read in (('kt', 'ノット'), ('ft', 'フィート'), ('km', 'キロ'), ('m', 'メートル'), ('NM', '海里')):
        text = re.sub(rf'(?<=\d)\s?{unit}(?![A-Za-z])', read, text)
    text = re.sub(r'\s*(?<![A-Za-z])JST(?![A-Za-z])', '', text)
    return re.sub(r'(?<![\d/])(\d{1,2})/(\d{1,2})(?![\d/])(?: (\d{1,2}):(\d{2}))?', lambda m: f'{int(m[1])}月{int(m[2])}日' + (clock(m[3], m[4]) if m[3] else ''), text)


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


def keeping(folder, synth=synthesize, readings=None):
    """synth that keeps finished speech in the folder, so another try after a limit asks only for the rest."""
    def speak(engine, text):
        if engine == 'none':
            return synth(engine, text)
        text = spots.read_aloud(text, readings)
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


def trimmed(pcm):
    """One chapter without the silence, and the short bursts some services put, before and after the voice.

    A sound of at most 0.25 s cut off from the speech by at least 0.15 s of near-silence is dropped; speech is never shortened.
    """
    samples = array.array('h', pcm[:len(pcm) // 2 * 2])
    step = RATE // 100
    islands = []
    for i in range(0, len(samples), step):
        piece = samples[i:i + step]
        if max(max(piece), -min(piece)) > 800:
            n = i // step
            if islands and n - islands[-1][1] < 15:
                islands[-1][1] = n + 1
            else:
                islands.append([n, n + 1])
    if len(islands) > 1 and islands[-1][1] - islands[-1][0] <= 25:
        islands.pop()
    if len(islands) > 1 and islands[0][1] - islands[0][0] <= 25:
        islands.pop(0)
    if not islands:
        return pcm
    return samples[max(0, islands[0][0] - 5) * step:(islands[-1][1] + 10) * step].tobytes()


def narrate(engine, listed, path, synth=synthesize, progress=lambda n: None):
    """Write one WAV for the whole video. Returns [{start, voice, end}] per chapter (voice: when the speaking stops)."""
    timeline, t = [], 0.0
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        for n, chapter in enumerate(listed, 1):
            audio = synth(engine, chapter['text'])
            audio = LEAD + (audio if engine == 'none' else trimmed(audio))
            w.writeframes(audio + PAUSE)
            voice = t + len(audio) / 2 / RATE
            end = voice + len(PAUSE) / 2 / RATE
            timeline.append({'start': round(t, 3), 'voice': round(voice, 3), 'end': round(end, 3)})
            t = end
            progress(n)
    return timeline
