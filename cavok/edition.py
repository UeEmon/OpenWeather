"""Which edition of CAVOK this is. Both come from this one repository: a setting of the server chooses, nothing is built twice.

CAVOK_EDITION  cloud (when empty) or onprem
The cloud edition asks the AIs of the companies. The one on the premises also has a way to an AI of the organisation's own (inhouse.py),
and takes in its people by a link that the administrator hands over (users.py), because there may be no mail.
"""
import os

LABELS = {'cloud': 'Cloud版', 'onprem': 'オンプレ版'}


def name():
    """An unknown value stops CAVOK at the start (__main__.py): guessing could send to a company what should stay inside."""
    value = os.environ.get('CAVOK_EDITION', '').strip().lower() or 'cloud'
    if value not in LABELS:
        raise ValueError(f'CAVOK_EDITION は {" か ".join(LABELS)} にしてください（いまの値: {value}）。')
    return value


def label():
    return LABELS[name()]


def onprem():
    return name() == 'onprem'
