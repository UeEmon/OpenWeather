"""python -m cavok: the web server, the collector, the reference library, the chart collection, the document worker and the planned briefings in one process."""
import logging
import os
import signal
import threading
from pathlib import Path

from . import collector, edition, routes, server
from .atlas import Atlas
from .cases import Cases
from .documents import Documents
from .feedback import Feedback
from .library import Library
from .schedule import Schedule
from .readings import Readings
from .sponsors import Sponsors
from .spots import Spots
from .store import Store
from .users import Users
from .voices import Voices


class App:
    def __init__(self, data):
        self.store = Store(data / 'cavok.sqlite3')
        self.users = Users(data / 'users.sqlite3')
        self.feedback = Feedback(data / 'feedback.sqlite3')
        self.airways = data / 'airways'  # cycles of the AIP taken in on the settings screen
        self.library = Library(data / 'library.sqlite3')
        self.spots = Spots(self.library)
        self.readings = Readings(self.library)
        self.cases = Cases(data / 'cases.sqlite3')
        self.atlas = Atlas(data / 'atlas')
        self.sponsors = Sponsors(data / 'sponsors.sqlite3')
        self.documents = Documents(data / 'documents', self.store, self.library, self.spots, sponsors=self.sponsors, said=self.readings, cases=self.cases)
        self.voices = Voices(data / 'voices', self.documents)
        self.schedule = Schedule(data / 'plans.json', self.documents, may=self.users.may)


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    data, port, stop = Path(os.environ.get('CAVOK_DATA', '/data')), int(os.environ.get('PORT', '8080')), threading.Event()
    edition.name()  # a wrong value stops here
    app = App(data)
    routes.refresh(app.airways)
    web = server.serve(app, port)

    def leave(*_):
        stop.set()
        threading.Thread(target=web.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, leave)
    signal.signal(signal.SIGINT, leave)
    for work in (lambda: collector.loop(app.store, stop), lambda: app.library.loop(stop), lambda: app.atlas.loop(stop), lambda: app.documents.work(stop), lambda: app.schedule.loop(stop), lambda: app.users.watch(stop)):
        threading.Thread(target=work, daemon=True).start()
    logging.info('CAVOK (%s) on port %s', edition.name(), port)
    web.serve_forever()


if __name__ == '__main__':
    main()
