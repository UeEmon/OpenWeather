"""The six introducing themselves aloud, for the plan screen, where one of them is chosen.

The words are always the same, so each introduction is made once per AI, when somebody first asks for it, and then kept for everybody.
Whoever asks first pays for it: with their own key, or from their allowance for a donation.
"""
import hashlib
import logging
import re
import subprocess
import threading

from . import documents, guides, providers, speech

BOOKED = 'voice'  # stands in the book where a call for a document has its id
READ = {'日和': 'ひより', '渚': 'なぎさ', '茜色': 'あかね色', '疾風': 'はやて', '朝日': 'あさひ'}
NAME = re.compile(r'[0-9a-f]{32}\.mp3')


def words(who):
    return guides.INTRODUCTIONS[who] + guides.EXAMPLE


def aloud(who):
    """The same as it is sent to the voice: 日和 and 疾風 could be read in another way."""
    text = words(who)
    for written, read in READ.items():
        text = text.replace(written, read)
    return text


def file_name(engine, who):
    """Another name as soon as anything that changes the sound changes."""
    chosen = (engine, providers.TTS_MODELS[engine], guides.VOICES[who][engine], guides.MANNERS[who], providers.TTS_INSTRUCTIONS, speech.spoken(aloud(who)))
    return hashlib.sha256(repr(chosen).encode()).hexdigest()[:32] + '.mp3'


def mp3(pcm):
    done = subprocess.run(['ffmpeg', '-v', 'error', '-f', 's16le', '-ar', str(speech.RATE), '-ac', '1', '-i', 'pipe:0', '-b:a', '64k', '-f', 'mp3', 'pipe:1'],
                          input=pcm, capture_output=True, timeout=60)
    if done.returncode or not done.stdout:
        raise RuntimeError('音声の変換に失敗しました: ' + done.stderr.decode(errors='replace')[-300:])
    return done.stdout


class Voices:
    def __init__(self, folder, documents):
        self.folder, self.documents = folder, documents  # the documents know the book and the allowances
        self.locks = {who: threading.Lock() for who in guides.GUIDES}

    def engine(self):
        """The AI that would speak this person's video, or None. Call it inside providers.paid_by."""
        usual = documents.options()['voice']['default']
        return usual if usual in providers.TTS_MODELS else None  # a spare voice is nobody of the six

    def found(self, engine, who):
        """(AI, file name) of what can be heard at once. Without an AI of one's own that can speak, any that is kept will do."""
        for k in [engine] if engine else providers.TTS_MODELS:
            if (self.folder / (name := file_name(k, who))).exists():
                return k, name
        return None

    def told(self, engine, who):
        kept = self.found(engine, who)
        return {'text': words(who), 'url': f'/api/voices/{kept[1]}' if kept else None, 'by': providers.LABELS[kept[0]] if kept else None}

    def overview(self, person):
        with providers.paid_by(person, self.documents.usual_fund(person)):
            engine = self.engine()
            return {'can': bool(engine), 'voices': {who: self.told(engine, who) for who in guides.GUIDES}}

    def make(self, person, who):
        """The introduction of this one, made now unless it is kept already."""
        with providers.paid_by(person, self.documents.usual_fund(person)), providers.metered(self.used), self.locks[who]:
            engine = self.engine()
            if not self.found(engine, who):
                if not engine:
                    raise ValueError('声を作れるAIのキーがないため、まだ聞けません。設定画面でGeminiかOpenRouterのキーを入れると聞けます。')
                try:
                    sound = mp3(speech.trimmed(speech.synthesize(engine, aloud(who), who)))
                except Exception as exc:
                    logging.exception('introduction failed %s %s', who, engine)
                    raise providers.ProviderError(providers.explain(exc) or '声を作れませんでした。時間をおいて、もう一度お試しください。') from None
                self.folder.mkdir(parents=True, exist_ok=True)
                target = self.folder / file_name(engine, who)
                part = target.with_suffix('.part')
                part.write_bytes(sound)
                part.replace(target)
            return self.told(engine, who)

    def used(self, call):
        fund, person = providers.fund(), providers.payer()
        usd = self.documents.book.enter(BOOKED, '担当の自己紹介の声', BOOKED, {**call, 'fund': bool(fund)})
        if fund and usd:
            self.documents.sponsors.use(fund, person, BOOKED, usd)

    def file(self, name):
        target = self.folder / name
        return target if NAME.fullmatch(name) and target.is_file() else None
