"""The spare voice: a VOICEVOX engine beside CAVOK, which reads a video when no AI service can speak.

It is nobody of those who brief (guides.py): it says that it is a BOT, so that its voice is not taken for one of theirs.
Only the trainee, who briefs for the organisation's own AI and has no other voice, speaks with it under her own name.
VOICEVOX asks for the name of the voice wherever its sound is used (CREDIT).
"""
import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave

from . import providers

NAME = 'voicevox'
CREDIT, STYLE = 'VOICEVOX:四国めたん', 2  # the voice and the number the engine knows it by; both change together
GREETING = 'ブリーフィングを、予備のBOT音声でお伝えします。'
SPEED, TRAINEE_SPEED = 1.0, 1.02
SECONDS = 180  # for one piece, on a slow processor
LONGEST = 80  # letters in one piece
RATE = 24000
PAUSE = b'\0\0' * int(0.25 * RATE)  # between two pieces, besides the 0.2 s of silence that the engine leaves

# What the engine misreads or breaks in two: {as written: (as said, the mora after which the pitch falls, 0 for none)}.
WORDS = {'着氷': ('チャクヒョウ', 0), 'しゅう雪': ('シュウセツ', 0), '日本付近': ('ニホンフキン', 4), 'BOT音声': ('ボットオンセイ', 4),
         '横風': ('ヨコカゼ', 0), '雲底': ('ウンテイ', 0), '高層雲': ('コウソウウン', 3), '寒気': ('カンキ', 1), '凍雨': ('トウウ', 1), '雲頂': ('ウンチョウ', 0), '雲域': ('ウンイキ', 0),
         '北東進': ('ホクトウシン', 3), '南東進': ('ナントウシン', 3), '凍結高度': ('トウケツコウド', 5), '強雨': ('キョウウ', 1), '渦度': ('カド', 1)}
TIME = providers.CLOCK
NUMERAL = '(?:ヒャク|ビャク|ピャク|セン|ゼン|マン|ジュウ|イチ|ニ|ヒト|フタ|サン|ヨン|ゴ|ロク|ロッ|ナナ|ハチ|ハッ|キュウ)'
FIGURE = re.compile(f'(?:(?!フタ){NUMERAL})*フタ{NUMERAL}+')  # フタ is no figure to it


class Failed(RuntimeError):
    pass


def address():
    return os.environ.get('CAVOK_VOICEVOX_URL', '').rstrip('/')


def configured():
    return bool(address())


def ask(path, body=None, **query):
    request = urllib.request.Request(f'{address()}/{path}?{urllib.parse.urlencode(query)}', data=json.dumps(body).encode() if body is not None else b'',
                                     headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=SECONDS) as answer:
            return answer.read()
    except (OSError, urllib.error.URLError) as exc:
        raise Failed('予備のBOT音声（VOICEVOX）が応答しません。') from exc


def words(text):
    """The entries for the engine's dictionary that this text needs."""
    found = {w: said for w, said in WORDS.items() if w in text}
    found.update({t: (t, 0) for t in TIME.findall(text)})
    found.update({f: (f, 0) for f in FIGURE.findall(TIME.sub(' ', text))})
    return found


def entry(surface, said, falls):
    wide = surface.translate({c: c + 0xFEE0 for c in range(0x21, 0x7F)})  # the dictionary is kept in full width
    return {'surface': wide, 'priority': 9, 'part_of_speech': '名詞', 'part_of_speech_detail_1': '固有名詞', 'part_of_speech_detail_2': '一般', 'part_of_speech_detail_3': '*',
            'inflectional_type': '*', 'inflectional_form': '*', 'stem': '*', 'yomi': said, 'pronunciation': said, 'accent_type': falls, 'accent_associative_rule': '*', 'context_id': 1348}


def pieces(text):
    """One sentence at a time, and a long one in parts: the memory the engine takes grows with the length, and 200 letters at once need more than 1.2 GB."""
    out = []
    for sentence in re.findall('[^。]+。?', text):
        part = ''
        for clause in re.findall('[^、]+、?', sentence):
            if part and len(part) + len(clause) > LONGEST:
                out.append(part)
                part = ''
            part += clause
        out.append(part)
    return [p for p in out if p.strip(' 。、')]


def speak(text, speed=SPEED):
    """WAV bytes. The words go along every time, because the engine forgets them when it starts again."""
    listed = {str(uuid.uuid5(uuid.NAMESPACE_URL, 'cavok:' + w)): entry(w, *said) for w, said in words(text).items()}
    if listed:
        ask('import_user_dict', listed, override='true')
    sound = b''
    for piece in pieces(text):
        query = json.loads(ask('audio_query', text=piece, speaker=STYLE))
        with wave.open(io.BytesIO(ask('synthesis', {**query, 'speedScale': speed, 'outputSamplingRate': RATE, 'outputStereo': False}, speaker=STYLE))) as w:
            sound += (PAUSE if sound else b'') + w.readframes(w.getnframes())
    return providers.wav_bytes(sound, RATE)
