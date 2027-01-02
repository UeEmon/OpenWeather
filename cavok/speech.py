"""Narration audio from the Gemini or ChatGPT (OpenAI) speech APIs, the spare voice of VOICEVOX, or silence (captions only)."""
import array
import hashlib
import re
import shutil
import subprocess
import wave

from . import providers, spots, voicevox
from .guides import GUIDES, MANNERS, TRAINEE, VOICES
from .places import NAME_READINGS

RATE = 24000
SILENT_CHARS_PER_SECOND = 7.0
LEAD, PAUSE = b'\0\0' * int(0.3 * RATE), b'\0\0' * int(0.9 * RATE)  # before and after each chapter


# How words are read, by kind. The book of readings (readings.py) lists these same tables, so a word is put right in one place.
ABBREVIATIONS = [('SIGMET', 'シグメット'), ('METAR', 'メター'), ('TAF', 'タフ'), ('BECMG', 'ビカミング'), ('TEMPO', 'テンポ')]
UNITS = [('kt/1,000ft', 'ノット毎千フィート'), ('hPa', 'ヘクトパスカル'), ('℃', '度'), ('°C', '度'), ('〜', 'から')]
TERMS = [('代替地点', 'ダイタイ地点'), ('代替地', 'ダイタイチ'), ('代替', 'ダイタイ'),
         ('10分比', 'ジュウブンヒ'), ('西高東低', 'セイコウトウテイ'), ('雲量', 'ウンリョウ'), ('しゅう雪', 'シュウセツ'), ('驟雪', 'シュウセツ'), ('しゅう雨', 'シュウウ'), ('驟雨', 'シュウウ'), ('霧雪', 'ムセツ'),
         ('最下層', 'サイカソウ'), ('下層', 'カソウ'), ('中層', 'チュウソウ'), ('上層', 'ジョウソウ'), ('低層', 'テイソウ'), ('高層', 'コウソウ')]
AREAS = [('千島', 'チシマ'), ('三陸沖', 'サンリクオキ'), ('沿海州', 'エンカイシュウ'), ('ボッ海', 'ボッカイ'), ('黄海', 'コウカイ'), ('華北', 'カホク'), ('華中', 'カチュウ'), ('華南', 'カナン'),
         ('北日本', 'キタニホン'), ('東日本', 'ヒガシニホン'), ('西日本', 'ニシニホン')]
READINGS = [*ABBREVIATIONS, *UNITS, *TERMS, ('ソウ雲', 'ソウウン'), *AREAS]  # ソウ雲: a layer above with 雲 after it, as in 下層雲
SKY = {'SKC': 'スカイクリア', 'CAVOK': 'キャボック', 'NSC': 'ノーシグニフィカントクラウド', 'FEW': 'フュー', 'SCT': 'スキャッタード', 'BKN': 'ブロークン',
       'OVC': 'オーバーキャスト', 'VV': 'バーティカルビジビリティ', 'okta': 'オクター', 'oktas': 'オクター'}
SKY_WORD = re.compile(r'(?<![A-Za-z])(' + '|'.join(SKY) + r')(?![A-Za-z])(\d{3}(?!\d))?')  # alone, or with a height as in BKN008


TIME_DIGITS = ('マル', 'ヒト', 'フタ', 'サン', 'ヨン', 'ゴウ', 'ロク', 'ナナ', 'ハチ', 'キュウ')


def clock(hour, minute):
    """A time of day in four digits: 15:00 -> ヒトゴウマルマル. A 5 of the minutes is short, 21:50 -> フタヒトゴマル, but not twice, which would sound like 午後."""
    said = lambda digits: ''.join(TIME_DIGITS[int(d)] for d in digits)
    minutes = f'{int(minute):02d}'
    return said(f'{int(hour):02d}') + (said(minutes) if minutes == '55' else said(minutes).replace('ゴウ', 'ゴ'))


# A date and a time without a space between them: 12/2615:00, and 12/271:00 where it can only be one day and hour.
RUN_TOGETHER = re.compile(r'(?<![\d/])((?:1[0-2]|0?[1-9])/(?:3[01]|[12]\d|0?[1-9]))((?:[01]\d|2[0-4]|(?<=2[3-9])\d|(?<=22)[5-9]):[0-5]\d)(?!\d)')


HOUR = r'(?<![\d.,/:A-Za-z])(2[0-4]|[01]?\d)'
CLOCK = HOUR + r'(?:時(?!間)(?:([0-5]?\d)分|(半))?|:([0-5]\d)(?!\d|:\d))'
UNTIL = r'\s*(?:〜|～|から|-)\s*'
AFTERNOON = re.compile(r'午(前|後) ?' + CLOCK + '(?:(' + UNTIL + ')' + CLOCK + ')?')


def full_clock(text):
    """Every time of day written with its hour and minutes, so that it is read in four digits: 12〜13時 -> 12:00から13:00."""
    text = re.sub(r'(?<=\d) (?=時(?!間))', '', re.sub(HOUR + r':([0-5]\d):00(?![\d:])', r'\1:\2', text))
    text = re.sub(HOUR + r' ?[:∶] ?(?=[0-5]\d(?!\d))', r'\1:', text)
    text = re.sub(r'(?<=夜)([6-9]|1[01])(?=時(?!間))', lambda m: str(int(m[1]) + 12), text)
    before = None
    while before != text:  # an hour that shares its 時 with the next one, also in a row such as 6、9、12時
        before, text = text, re.sub(HOUR + r'(?=\s*(?:〜|～|から|-|、|・)\s*(?:2[0-4]|[01]?\d)時(?!間))', r'\1時', text)

    def half_day(m):
        later = 12 * (m[1] == '後')
        minute = lambda h, a, b, c: f"{int(h) + later * (int(h) < 12):02d}:{30 if b else int(a or c or 0):02d}"
        return minute(*m.group(2, 3, 4, 5)) + (m[6] + minute(*m.group(7, 8, 9, 10)) if m[6] else '')
    text = AFTERNOON.sub(half_day, text)
    text = re.sub(HOUR + '時半', r'\1:30', text).replace('正午', '12:00')
    text = re.sub(r'(?<![\d.,/:A-Za-z])([01]\d|2[0-4])([0-5]\d)(?= ?(?:JST|UTC|Z)(?![A-Za-z]))', r'\1:\2', text)
    return re.sub(r'(?<=:\d\d)-(?=\d{1,2}:\d\d)', 'から', re.sub(CLOCK, lambda m: f"{int(m[1]):02d}:{30 if m[3] else int(m[2] or m[4] or 0):02d}", text))


DIGITS = ('ゼロ', 'ヒト', 'フタ', 'サン', 'ヨン', 'ゴ', 'ロク', 'ナナ', 'ハチ', 'キュウ')
SOFTENED = {'サンヒャク': 'サンビャク', 'ロクヒャク': 'ロッピャク', 'ハチヒャク': 'ハッピャク', 'サンセン': 'サンゼン', 'ハチセン': 'ハッセン'}
FIGURE = re.compile(r'(?<![\d.])(\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.(\d+))?(?!つ|(?<![\d.,][12])(?<=[12])人)')


def whole(n):
    """A whole number below 100,000,000 as aviators say it: 120 -> ヒャクフタジュウ, 12,000 -> イチマンフタセン."""
    if n >= 10000:
        return ('イチ' if n < 20000 else whole(n // 10000)) + 'マン' + (whole(n % 10000) if n % 10000 else '')
    out = ''
    for size, name in ((1000, 'セン'), (100, 'ヒャク'), (10, 'ジュウ')):
        count, n = divmod(n, size)
        if count:
            said = ('' if count == 1 else DIGITS[count]) + name
            out += SOFTENED.get(said, said)
    if out and n in (1, 2):  # the last digit after others is said the everyday way: 21 -> フタジュウイチ, 12 -> ジュウニ
        return out + ('イチ', 'ニ')[n - 1]
    return out + DIGITS[n] if n or not out else out


def figure(match):
    """A figure in words. One digit at a time after letters (in English after a single one, as in the airway Y10) and when it starts with 0."""
    digits = match[1].replace(',', '')
    before = re.search('[A-Za-z]*$', match.string[:match.start()])[0]
    if len(before) == 1 and not match[2]:
        return ''.join(LEVEL_DIGITS[int(d)] for d in digits)
    apart = before or len(digits) > 8 or len(digits) > 1 and digits[0] == '0'
    each = lambda t: ''.join(DIGITS[int(d)] for d in t)
    return (each(digits) if apart else whole(int(digits))) + ('テン' + each(match[2]) if match[2] else '')


MONTHS = 'イチ ニ サン シ ゴ ロク シチ ハチ ク ジュウ ジュウイチ ジュウニ'.split()
DAYS = ('ツイタチ フツカ ミッカ ヨッカ イツカ ムイカ ナノカ ヨウカ ココノカ トオカ ジュウイチニチ ジュウニニチ ジュウサンニチ ジュウヨッカ ジュウゴニチ ジュウロクニチ ジュウシチニチ ジュウハチニチ ジュウクニチ ハツカ '
        'ニジュウイチニチ ニジュウニニチ ニジュウサンニチ ニジュウヨッカ ニジュウゴニチ ニジュウロクニチ ニジュウシチニチ ニジュウハチニチ ニジュウクニチ サンジュウニチ サンジュウイチニチ').split()
LETTERS = dict(zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ', (
    'アルファ ブラボー チャーリー デルタ エコー フォックストロット ゴルフ ホテル インディア ジュリエット キロ リマ マイク '
    'ノベンバー オスカー パパ ケベック ロメオ シエラ タンゴ ユニフォーム ビクター ウイスキー エックスレイ ヤンキー ズールー').split()))
LETTER_NAMES = dict(zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ', (
    'エー ビー シー ディー イー エフ ジー エイチ アイ ジェイ ケー エル エム エヌ オー ピー キュー アール エス ティー ユー ブイ ダブリュー エックス ワイ ゼット').split()))
AIRCRAFT_TYPE = re.compile(r'(?<![A-Za-z0-9])([A-Z]{1,3})-(\d{1,3})([A-Z]?)(?![A-Za-z0-9])')  # with a hyphen, as in C-130 or P-3C
HEMISPHERES = {'N': '北緯', 'S': '南緯', 'E': '東経', 'W': '西経'}
LEVEL_DIGITS = ('ゼロ', 'ワン', 'ツー', 'スリー', 'フォー', 'ファイブ', 'シックス', 'セブン', 'エイト', 'ナイナー')
# FL350, フライトレベル350 or FL200/380; a second figure with a unit, as in FL350から100kt, is not a level.
FLIGHT_LEVEL = re.compile(r'(?<![A-Za-z])(?:フライトレベル ?(?:FL ?)?|FL ?)(\d{2,3})(?!\d)(?:(?:/|から|-)(\d{3})(?! ?[\d,.A-Za-z°度℃%％ノフメキヘ]))?')


def level(digits):
    """A flight level in words, one digit at a time in English: 350 -> フライトレベルスリーファイブゼロ."""
    return 'フライトレベル' + ''.join(LEVEL_DIGITS[int(d)] for d in digits)


# 滑走路16, RWY 16R/34L; not a count or a length such as 滑走路2本 or 滑走路10km.
STRIP = r'(3[0-6]|[0-2]\d|[1-9])([LRC](?![A-Za-z]))?(?! ?(?:[.,:]?\d|[A-Za-z%℃°]|本|か所|カ所|箇所|つ|件|時|分|日|月|度|メートル|フィート|キロ|ノット))'
RUNWAY = re.compile(r'(?:滑走路|ランウェイ|(?<![A-Za-z])(?:RWY|[Rr]unway)) ?' + STRIP + '(?: ?[/・と、] ?' + STRIP + ')?')
SIDES = {'L': 'レフト', 'R': 'ライト', 'C': 'センター'}


def runway(match):
    """A runway in English with two digits: 滑走路16 -> ランウェイ ワンシックス, RWY 4L -> ランウェイ ゼロフォーレフト."""
    said = lambda n, side: ''.join(LEVEL_DIGITS[int(d)] for d in n.zfill(2)) + SIDES.get(side, '')
    return 'ランウェイ ' + said(match[1], match[2]) + ('、' + said(match[3], match[4]) if match[3] else '')


def everyday(n):
    return whole(n).replace('ヒト', 'イチ').replace('フタ', 'ニ')


LENGTH = re.compile(r'(?<![\d.,A-Za-z])(?:(\d{1,3})( ?(?:から|、|・) ?))?(\d{1,3})(?:\.(\d+))? ?(時間|分)')


def length(match):
    """A length of time the everyday way: 1時間 -> イチジカン, 2時間 -> ニジカン, 4時間 -> ヨジカン, 20分 -> ニジュウ分."""
    first, joint, n, part, unit = match.groups()
    said = everyday(int(n))
    if part:
        said = ('イッ' if n == '1' else said) + 'テン' + ''.join(everyday(int(d)) for d in part)
    if unit == '時間':  # only the last digit changes before ジカン: ヨジカン and クジカン
        said = re.sub('ヨン$', 'ヨ', re.sub('キュウ$', 'ク', said)) + 'ジカン'
    else:
        said += unit
    return (everyday(int(first)) + joint if first else '') + said


def aircraft(match):
    """An aircraft type the everyday way: C-130 -> シーヒャクサンジュウ, F-15 -> エフジュウゴ, and one digit in English: C-2 -> シーツー."""
    names = lambda letters: ''.join(LETTER_NAMES[c] for c in letters)
    n = int(match[2])
    said = LEVEL_DIGITS[n].replace('ナイナー', 'ナイン') if n < 10 else everyday(n)
    return names(match[1]) + said + names(match[3])


def bearing(digits):
    """A wind direction in words: 010 -> まるジュウ, 120 -> ヒャクフタジュウ, and 0 -> サンビャクロクジュウ."""
    n = int(digits) % 360 or 360
    return ('' if n >= 100 else 'まる' if n >= 10 else 'まるまる') + whole(n)


# A figure is a wind direction when it carries °, has three digits from 0, or follows 風向. Latitudes such as 北緯35° or 35°N are not.
DIRECTION = re.compile(r'(?<![\d.,/緯経-])(?:(\d{1,3}) ?°(?! ?[NSEWC\d])|(\d{1,3}) ?°(?=\d+(?:kt|ノット))|(0\d\d) ?度|(?<=風向)(\d{1,3}) ?度|(?<=風向[はがを])(\d{1,3}) ?度)')
FIRST_OF_TWO = re.compile(r'(?<![\d.,/緯経-])(\d{3})°?(?=(?:〜|から|-)\d{3} ?[°度])')


# 1万2千フィート, 3千ft: heights written with the units of the figures.
THOUSANDS = re.compile(r'(?<![\d.,])(?=\d)(?:(\d{1,2})万)?(?:(\d)千)?(?<=[万千])(?= ?(?:ft|フィート|メートル))', re.I)
PLACE_NAME = re.compile('|'.join(sorted(NAME_READINGS, key=len, reverse=True)))  # a name inside a longer one comes later
HALF_WIDTH = {**str.maketrans('０１２３４５６７８９／：', '0123456789/:'), **{code: code - 0xFEE0 for code in (*range(0xFF21, 0xFF3B), *range(0xFF41, 0xFF5B))}}  # and the letters

# The grades of rain, turbulence and icing, when they stand alone as a name: 並の乱気流, 強の着氷. Not in 強い, 強風, 並ぶ or 勉強.
GRADE = re.compile(r'(?:(?<=強度)|(?<![一-龥々]))([弱並強])(?=$|[\s、。・,，)）」』\]/〜～:：-]|[のはがをとにもでへや]|から|まで|または|か(?!っ)|だ|以上|以下|程度|乱気流|着氷|しゅう)')
GRADE_READ = {'弱': 'ジャク', '並': 'ナミ', '強': 'キョウ'}


def spoken(text):
    """How the abbreviations on the screen are read aloud."""
    text = PLACE_NAME.sub(lambda m: NAME_READINGS[m[0]], text.translate(HALF_WIDTH))
    text = RUN_TOGETHER.sub(r'\1 \2', text)
    text = re.sub(r'(?<=\d)(?:(?<!\d\d\d)， ?(?=\d{3}(?!\d))|[，、,] ?(?=000(?!\d)))', ',', text)  # １，０００ and 1, 000
    text = THOUSANDS.sub(lambda m: str(int(m[1] or 0) * 10000 + int(m[2] or 0) * 1000), text)
    text = re.sub(r'(?<=\d) ?feet(?![A-Za-z])', 'ft', text, flags=re.I)
    text = re.sub(r'(?<=\d)-(?=\d[\d,]* ?(?:ft|フィート))', 'から', text, flags=re.I)
    text = re.sub(r'(?<=\d) ?(kt|ft|km)s?(?![A-Za-z])', lambda m: m[1].lower(), text, flags=re.I)  # 20Kt and 20 KT as well
    text = re.sub(r'(?<=\d)～(?=\d)', '〜', text)
    text = GRADE.sub(lambda m: GRADE_READ[m[1]], text)
    text = RUNWAY.sub(runway, text)
    text = AIRCRAFT_TYPE.sub(aircraft, full_clock(text))
    text = FIRST_OF_TWO.sub(lambda m: bearing(m[1]) + '度', text)
    text = DIRECTION.sub(lambda m: bearing(next(filter(None, m.groups()))) + '度', text)
    text = SKY_WORD.sub(lambda m: SKY[m[1]] + ''.join(DIGITS[int(d)] for d in m[2] or ''), text)
    for written, read in READINGS:
        text = text.replace(written, read)
    text = re.sub(r'(?<![\d.])(\d+(?:\.\d+)?) ?° ?([NSEW])(?![A-Za-z])', lambda m: HEMISPHERES[m[2]] + m[1] + '度', text)
    text = FLIGHT_LEVEL.sub(lambda m: level(m[1]) + ('から' + level(m[2]).removeprefix('フライトレベル') if m[2] else ''), text)
    text = re.sub(r'(\d+)/(\d+)地点', r'\2地点のうち\1地点', text)
    text = re.sub(r'(?<![\d/-])(\d{4})([/-])(\d{1,2})\2(\d{1,2})(?![\d/-])', r'\1年\3月\4日', text)
    text = re.sub(r'(?<![\d/])(1[0-2]|0?[1-9])/(3[01]|[12]\d|0?[1-9])(?![\d/]|以上|以下|程度|件)', r'\1月\2日', text)
    text = re.sub(r'(?<=\d日) ?[(（]([月火水木金土日])(?:曜日?)?[)）]', r'、\1曜日', text)
    # A full stop parts the date from the time. After a comma the voice ran on, as if both were one word.
    text = re.sub(r'(?:(?<=日)(の?)[\s、,]*)?(?<![\d:])(\d{1,2}):(\d{2})(?!\d|:\d)', lambda m: {None: '', '': '。', 'の': 'の、'}[m[1]] + clock(m[2], m[3]), text)
    text = re.sub(r'(?<=[A-Za-z])-(?=\d)', '', text)  # a hyphen inside a name is not a minus
    text = re.sub(r'(?<![\d.])-(?=\d)', 'マイナス', text)
    for unit, read in (('kt', 'ノット'), ('ft', 'フィート'), ('km', 'キロ'), ('mm/h', 'ミリ毎時'), ('mm', 'ミリ'), ('m', 'メートル'), ('[%％]', 'パーセント')):
        text = re.sub(rf'(?<=\d)\s?{unit}(?![A-Za-z])', read, text)
    text = re.sub(r'(?<=\d) ?NM(?![A-Za-z])|(?<![A-Za-z])NM(?![A-Za-z])|海里', 'マイル', text)
    text = re.sub(r'\s*(?<![A-Za-z])JST(?![A-Za-z])', '', text)
    # Dates are said the everyday way, unlike the other figures.
    text = re.sub(r'(?<!\d)(\d{4})年', lambda m: everyday(int(m[1])) + '年', text)
    text = re.sub(r'(?<![\d.,])(1[0-2]|0?[1-9])月', lambda m: MONTHS[int(m[1]) - 1] + 'ガツ', text)
    text = re.sub(r'(?<![\d.,])1日(?=[間中])', 'イチニチ', text)
    text = re.sub(r'(?<![\d.,])(3[01]|[12]\d|0?[1-9])日', lambda m: DAYS[int(m[1]) - 1], text)
    for unit, read in (('時(?!間)', 'ジ'), ('°', '度')):  # beside katakana these could be read in another way
        text = re.sub(rf'(?<=\d){unit}', read, text)
    text = FIGURE.sub(figure, LENGTH.sub(length, text))
    return re.sub(r'(?<![A-Za-z])[A-Z](?![A-Za-z])', lambda m: LETTERS[m[0]], text)  # a letter alone, as in 候補A or Y10


def to_pcm(audio):
    """Any audio file ffmpeg can read -> mono 16-bit PCM at RATE."""
    done = subprocess.run(['ffmpeg', '-v', 'error', '-i', 'pipe:0', '-ac', '1', '-ar', str(RATE), '-f', 's16le', 'pipe:1'],
                          input=audio, capture_output=True, timeout=120)
    if done.returncode or not done.stdout:
        raise RuntimeError('音声の変換に失敗しました: ' + done.stderr.decode(errors='replace')[-300:])
    return done.stdout


def synthesize(engine, text, guide='hiyori'):
    if engine == 'none':
        seconds = max(3.0, len(text) / SILENT_CHARS_PER_SECOND)
        return b'\0\0' * int(seconds * RATE)
    if engine == voicevox.NAME:
        return to_pcm(voicevox.speak(spoken(text), *([voicevox.TRAINEE_SPEED] if guide == TRAINEE else [])))
    return to_pcm(providers.speak(engine, spoken(text), guide))


def keeping(folder, synth=None, readings=None, guide='hiyori'):
    """synth, or the ordinary speech of this guide, that keeps finished speech in the folder, so another try after a limit asks only for the rest."""
    synth = synth or (lambda engine, text: synthesize(engine, text, guide))

    def speak(engine, text):
        if engine == 'none':
            return synth(engine, text)
        text = spots.read_aloud(text, readings)
        chosen = (engine, providers.TTS_MODELS.get(engine), VOICES[guide].get(engine), MANNERS[guide], providers.TTS_INSTRUCTIONS, spoken(text))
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


def credit(engine, guide):
    name = GUIDES[guide]
    if engine == voicevox.NAME:
        return f'音声: {voicevox.CREDIT}' + (f'によるAI合成音声（担当 {name}）' if guide == TRAINEE else '（予備のBOT音声）')
    if engine in providers.LABELS:
        return f'音声: {providers.LABELS[engine]}によるAI合成音声（担当 {name}）'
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
