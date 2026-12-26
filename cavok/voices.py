"""The six introducing themselves aloud, for the plan screen, where one of them is chosen.

The words are always the same, so each introduction is made once, by Gemini, when somebody first asks for it, and then kept for everybody.
Whoever asks first pays for it: with their own key, or from their allowance for a donation.
"""
import hashlib
import logging
import re
import subprocess
import threading

from . import guides, providers, speech

ENGINE = 'gemini'  # and no other: these are the voices that were chosen for the six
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


def file_name(who):
    """Another name as soon as anything that changes the sound changes."""
    chosen = (ENGINE, providers.TTS_MODELS[ENGINE], guides.VOICES[who][ENGINE], guides.MANNERS[who], providers.TTS_INSTRUCTIONS, speech.spoken(aloud(who)))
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

    def told(self, who):
        kept = (self.folder / file_name(who)).exists()
        return {'text': words(who), 'url': f'/api/voices/{file_name(who)}' if kept else None, 'by': providers.LABELS[ENGINE]}

    def overview(self, person):
        with providers.paid_by(person, self.documents.usual_fund(person)):
            return {'can': ENGINE in providers.speakers(), 'voices': {who: self.told(who) for who in guides.GUIDES}}

    def make(self, person, who):
        """The introduction of this one, made now unless it is kept already."""
        with providers.paid_by(person, self.documents.usual_fund(person)), providers.metered(self.used), self.locks[who]:
            target = self.folder / file_name(who)
            if not target.exists():
                if ENGINE not in providers.speakers():
                    raise ValueError('GeminiのキーかOpenRouterのつながりがないため、まだ聞けません。設定画面でどちらかを入れると聞けます。')
                try:
                    sound = mp3(speech.trimmed(speech.synthesize(ENGINE, aloud(who), who)))
                except Exception as exc:
                    logging.exception('introduction failed %s', who)
                    raise providers.ProviderError(providers.explain(exc) or '声を作れませんでした。時間をおいて、もう一度お試しください。') from None
                self.folder.mkdir(parents=True, exist_ok=True)
                part = target.with_suffix('.part')
                part.write_bytes(sound)
                part.replace(target)
            return self.told(who)

    def used(self, call):
        fund, person = providers.fund(), providers.payer()
        usd = self.documents.book.enter(BOOKED, '担当の自己紹介の声', BOOKED, {**call, 'fund': bool(fund)})
        if fund and usd:
            self.documents.sponsors.use(fund, person, BOOKED, usd)

    def file(self, name):
        target = self.folder / name
        return target if NAME.fullmatch(name) and target.is_file() else None
