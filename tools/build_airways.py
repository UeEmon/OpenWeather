"""Make cavok/airways.json, the airways a new installation starts with, from the map data of the AIP.

    python tools/build_airways.py <folder with the four KML files of one cycle>

The settings screen takes the same files, so this is only for the copy in Git.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cavok import aip  # noqa: E402

if __name__ == '__main__':
    data = aip.from_kml({f.name: f.read_bytes() for f in Path(sys.argv[1]).iterdir() if aip.KML_NAME.search(f.name)})
    (Path(__file__).resolve().parent.parent / 'cavok' / 'airways.json').write_text(aip.text(data), encoding='utf-8')
    print(len(data['points']), 'points', len(data['segments']), 'segments', sum(s[4] for s in data['segments']), 'one way')
