"""The six who brief. Each document has one of them, who answers its questions and speaks its video.

They differ in name, picture and voice only: every answer is prepared the same way. Pictures and colours are in web/guides.js.
"""
import secrets

GUIDES = {'hiyori': 'ひより', 'nagisa': 'なぎさ', 'akane': 'あかね', 'hayate': 'はやて', 'asahi': 'あさひ', 'aoto': 'あおと'}
# The voice of each with every AI that can speak. Google tells the sex of its voices; OpenAI does not, so those are chosen by the name alone.
VOICES = {
    'hiyori': {'gemini': 'Zephyr', 'openai': 'coral'},
    'nagisa': {'gemini': 'Erinome', 'openai': 'marin'},
    'akane': {'gemini': 'Kore', 'openai': 'nova'},
    'hayate': {'gemini': 'Puck', 'openai': 'ash'},
    'asahi': {'gemini': 'Algieba', 'openai': 'onyx'},
    'aoto': {'gemini': 'Charon', 'openai': 'cedar'},
}


def assign(wanted=None):
    """The one who was asked for, or anyone when nobody was."""
    if wanted in (None, ''):
        return secrets.choice(list(GUIDES))
    if not isinstance(wanted, str) or wanted not in GUIDES:
        raise ValueError('担当の指定が正しくありません。')
    return wanted
