"""python -m cavok: the web server, the collector, the reference library, the chart collection and the document worker in one process."""
import logging
import os
import signal
import threading
from pathlib import Path

from . import collector, providers, routes, server
from .atlas import Atlas
from .documents import Documents
from .library import Library
from .store import Store
from .users import Users


class App:
    def __init__(self, data):
        self.store = Store(data / 'cavok.sqlite3')
        self.users = Users(data / 'users.sqlite3')
        self.airways = data / 'airways'  # cycles of the AIP taken in on the settings screen
        self.library = Library(data / 'library.sqlite3')
        self.atlas = Atlas(data / 'atlas')
        self.documents = Documents(data / 'documents', self.store, self.library)


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    data, port, stop = Path(os.environ.get('CAVOK_DATA', '/data')), int(os.environ.get('PORT', '8080')), threading.Event()
    app = App(data)
    routes.refresh(app.airways)
    web = server.serve(app, port)

    def leave(*_):
        stop.set()
        threading.Thread(target=web.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, leave)
    signal.signal(signal.SIGINT, leave)
    for work in (lambda: collector.loop(app.store, stop), lambda: app.library.loop(stop), lambda: app.atlas.loop(stop), lambda: app.documents.work(stop)):
        threading.Thread(target=work, daemon=True).start()
    logging.info('CAVOK on port %s, AI keys: %s', port, ', '.join(providers.available()) or 'none')
    web.serve_forever()


if __name__ == '__main__':
    main()
