"""The names JMA uses for the seas and lands around Japan, for a position on the surface chart.

The names, and the borders where JMA draws one, come from two maps among its terms for forecasts: around Japan
(https://www.jma.go.jp/jma/kishou/know/yougo_hp/japan.html) and Asia with the north-west Pacific (.../asia.html). The borders were
read off the maps to about a degree; where a map only writes a name, the area around the name is taken.
"""
import re

from . import geo


def box(south, north, west, east):
    return [(south, west), (south, east), (north, east), (north, west)]


SEA_OF_JAPAN = [(34.5, 130), (36, 129.5), (38.5, 128.4), (40, 127.8), (42.3, 131), (43, 134.5), (46, 138.3), (50, 140.5), (50, 141.8), (46, 142), (43, 140.4), (41.3, 140.1), (39.5, 139.9),
                (37.6, 138.8), (36.8, 136.7), (35.6, 135.8), (35.6, 133), (34.5, 131.2)]
CORNERS = [((43.5, 135), (39.9, 140)), ((41.3, 129.7), (35.6, 135.8))]  # JMA's lines north and west of the middle of the Sea of Japan
# The first that holds the position counts, so the smaller ones stand before those around them. Longitudes run on past 180.
AREAS = [
    ('ボッ海', box(37, 41, 117.5, 121.5)), ('対馬近海', box(33.3, 34.9, 127.5, 130.3)), ('九州の西', box(31, 33.3, 127, 129.7)),
    ('四国の南', box(30, 32.7, 132, 135)), ('東海道沖', box(33, 34.6, 136, 138.9)), ('伊豆諸島', box(32, 34.9, 138.9, 140.8)),
    ('関東の東', box(34.5, 37.3, 141, 146)), ('三陸沖', box(37.3, 41.2, 142, 146)),
    ('北海道', box(41.4, 45.6, 139.8, 145.3)), ('北日本', box(37.6, 41.4, 139.5, 142)), ('東日本', box(34.5, 37.6, 136.5, 141)),
    ('西日本', box(33, 35.8, 130.6, 136.5)), ('西日本', box(31, 33, 129.7, 132)),
    ('サハリン', box(45.8, 54.5, 141.8, 144)), ('千島近海', [(43, 145.3), (45, 144.5), (48, 146), (51.5, 153), (50.5, 157), (48, 156.5), (45, 153.5), (43, 150), (42.7, 147)]),
    ('朝鮮半島', box(34.3, 41.5, 126.3, 129.5)), ('黄海', box(33, 40, 119.5, 126.3)), ('台湾海峡', box(22.5, 26, 117.5, 120)), ('台湾', box(21.9, 25.4, 120, 122.2)),
    ('沖縄', [(24, 122.2), (28, 122.2), (28, 130), (27, 129.8), (25.3, 127), (24, 124)]), ('東シナ海', box(26, 33, 120.5, 130.6)), ('沖縄の南', box(20, 28, 120.5, 130)),
    ('日本の南', box(20, 34.6, 130, 140)), ('小笠原諸島', box(20, 30, 140, 147)), ('マリアナ諸島', box(10, 20, 140, 150)), ('南鳥島', box(15, 30, 147, 160)), ('ウェーク島', box(13, 30, 160, 175)),
    ('日本の東', box(30, 44, 140, 155)), ('日本のはるか東', box(30, 44, 155, 170)), ('千島の東', box(44, 51, 150, 170)),
    ('カムチャツカ半島', box(51, 60, 156, 162.5)), ('カムチャツカの東', box(51, 60, 162.5, 170)), ('オホーツク海', box(44, 60, 140.8, 156)),
    ('ベーリング海', box(54, 66, 170, 200)), ('アリューシャン近海', box(49, 54, 170, 200)), ('アリューシャンの南', box(35, 49, 170, 200)), ('ミッドウェー諸島', box(15, 35, 170, 200)),
    ('フィリピンの東', box(8, 20, 125, 140)), ('南シナ海', box(5, 22, 108, 120)),
    ('沿海州', box(42.5, 48, 131, 140)), ('アムール川下流', box(48, 54, 131, 141.8)), ('アムール川中流', box(50, 54, 120, 131)), ('中国東北区', box(40, 50, 119, 131)),
    ('モンゴル', box(41.5, 51, 88, 119)), ('バイカル湖の西', box(51, 60, 90, 107)), ('バイカル湖の東', box(51, 60, 107, 120)), ('シベリア', box(54, 72, 60, 180)),
    ('華北', box(35, 41.5, 108, 120)), ('華中', box(27, 35, 108, 122)), ('華南', box(20, 27, 105, 120)), ('チベット', box(28, 38, 78, 95)), ('中国奥地', box(25, 45, 78, 110)),
]


def side(point, line):
    """Above 0 when the point is north-east of a line that runs from the north-west to the south-east."""
    (a, b), (c, d) = line
    return (point[0] - a) * (d - b) - (point[1] - b) * (c - a)


def name(lat, lon):
    """What JMA calls the waters or the land at a position, such as 日本海中部 or モンゴル付近, or None outside its maps."""
    lon %= 360
    if geo.inside((lat, lon), SEA_OF_JAPAN):
        return '日本海' + ('北部' if side((lat, lon), CORNERS[0]) > 0 else '中部' if side((lat, lon), CORNERS[1]) > 0 else '西部')
    found = next((n for n, area in AREAS if geo.inside((lat, lon), area)), None)
    return found and found + ('' if re.search('[海沖東西南峡]$', found) else '付近')
