import json
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from cavok import charts, flight, point
from tests.samples import PLAN, at, datasets, iso, png


def offline(url):
    raise OSError(url)


def bundle(**plan):
    return flight.gather(datasets().get, flight.validate({**PLAN, **plan}), offline)


class ForTheAI(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.work = Path(folder.name), Path(folder.name) / 'work'
        self.work.mkdir()

    def draw(self, name, *boxes, width=400, height=600):
        """A white picture with a dark frame around each (x, y, w, h)."""
        rows = [bytearray(b'\xff' * width) for _ in range(height)]
        for x, y, w, h in boxes:
            for i in range(y, y + h):
                for j in range(x, x + w):
                    if i in (y, y + h - 1) or j in (x, x + w - 1):
                        rows[i][j] = 0
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'gray', '-s', f'{width}x{height}', '-i', '-', str(self.folder / name)], input=b''.join(rows), check=True)
        return {'id': 'chart:' + name.split('.')[0], 'file': name, 'issued': at(22, 0), 'valid': at(22, 6)}

    def test_blank_margins_are_cut_off_and_nothing_is_made_smaller(self):
        entry = self.draw('a.png', (50, 100, 200, 300))
        picture, note = charts.for_ai(entry, self.folder, self.work)
        self.assertEqual((picture.parent, note), (self.work, ''))
        self.assertEqual(point.size_of(picture), (200 + 2 * charts.MARGIN, 300 + 2 * charts.MARGIN))
        ink = point.cropped(picture, (0, 0, *point.size_of(picture)), ['rawvideo'], 'gray').translate(charts.INK)
        self.assertEqual(sum(ink), 2 * (200 + 300) - 4)  # the whole frame is still there

    def test_only_the_half_of_the_cross_section_for_the_flight(self):
        entry = self.draw('section.png', (20, 20, 360, 250), (40, 320, 300, 260))
        for hours, size, word in ((6, (360, 250), '上段'), (12, (300, 260), '下段')):
            picture, note = charts.for_ai({**entry, 'valid': at(22, hours)}, self.folder, self.work)
            self.assertEqual(point.size_of(picture), tuple(v + 2 * charts.MARGIN for v in size))
            self.assertIn(word, note)

    def test_the_whole_chart_when_something_is_unexpected(self):
        full, joined = self.draw('b.png', (0, 0, 400, 600)), self.draw('section.png', (20, 20, 360, 560))
        self.assertEqual(charts.for_ai(full, self.folder, self.work), (self.folder / 'b.png', ''))
        with self.assertLogs(level='WARNING'):  # no gap between the halves
            self.assertEqual(charts.for_ai(joined, self.folder, self.work), (self.folder / 'section.png', ''))
        (self.folder / 'c.png').write_bytes(b'not a picture')
        with self.assertLogs(level='WARNING'):
            self.assertEqual(charts.for_ai({'id': 'chart:c', 'file': 'c.png'}, self.folder, self.work)[0], self.folder / 'c.png')


    def test_of_a_page_given_as_text_only_its_picture_is_sent(self):
        page, text = self.folder / 'discussion.png', '本文' * 150
        self.assertEqual(charts.drawing(paper(1), text, page), 'discussion-drawing.png')
        self.assertEqual(point.size_of(self.folder / 'discussion-drawing.png'), (3, 2))
        picture, note = charts.for_ai({'id': 'chart:discussion', 'file': 'discussion.png', 'drawing': 'discussion-drawing.png'}, self.folder, self.work)
        self.assertEqual(picture, self.folder / 'discussion-drawing.png')
        self.assertIn('本文', note)
        for raw, words in ((paper(0), text), (paper(2), text), (paper(1, pages=2), text), (paper(1), ''), (paper(1), '本' * charts.TEXT_MAX), (b'%PDF-broken', text)):
            self.assertIsNone(charts.drawing(raw, words, page))
        with mock.patch('subprocess.run', side_effect=OSError):
            self.assertIsNone(charts.drawing(paper(1), text, page))


def paper(pictures, pages=1):
    """A PDF with this many pictures of 3 by 2 on its first page."""
    names = range(4 + pages, 4 + pages + pictures)
    draw = b''.join(b'/I%d Do\n' % n for n in names)
    parts = [b'<</Type/Catalog/Pages 2 0 R>>', b'<</Type/Pages/Kids[%s]/Count %d>>' % (b' '.join(b'%d 0 R' % (3 + i) for i in range(pages)), pages)]
    first = b'/Contents %d 0 R/Resources<</XObject<<%s>>>>' % (3 + pages, b''.join(b'/I%d %d 0 R' % (n, n) for n in names))
    parts += [b'<</Type/Page/Parent 2 0 R/MediaBox[0 0 99 99]%s>>' % (b'' if i else first) for i in range(pages)] + [b'<</Length %d>>stream\n%s\nendstream' % (len(draw), draw)]
    parts += [b'<</Type/XObject/Subtype/Image/Width 3/Height 2/ColorSpace/DeviceGray/BitsPerComponent 8/Length 6>>stream\n%s\nendstream' % (b'%d' % n * 6)[:6] for n in names]
    out, places = b'%PDF-1.4\n', []
    for i, p in enumerate(parts, 1):
        places.append(len(out))
        out += b'%d 0 obj%s\nendobj\n' % (i, p)
    return out + b'xref\n0 %d\n0000000000 65535 f \n' % (len(parts) + 1) + b''.join(b'%010d 00000 n \n' % n for n in places) + b'trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF' % (len(parts) + 1, len(out))


class Charts(unittest.TestCase):
    def ids(self, **plan):
        return [c['id'].split(':')[1] for c in charts.plan(bundle(**plan), at(22, 4), offline)]

    def test_altitude_chooses_the_charts(self):
        high, low, both = self.ids(), self.ids(altitude_ft=8000), self.ids(altitude_ft=None)
        self.assertIn('section', high)
        self.assertNotIn('low-fbsn', high)
        self.assertNotIn('section', low)
        self.assertTrue({'low-fbtk', 'low-fbsn'} <= set(low))
        self.assertTrue({'section', 'low-fbtk'} <= set(both))
        self.assertTrue({'surface-now', 'discussion', 'satellite', 'radar', 'sigwx', 'aerodrome-RJTT', 'aerodrome-RJSK'} <= set(high) & set(low))

    def test_a_forecast_chart_always_stands_beside_the_analysis(self):
        name = '{}_0_Z__C_010000_{}_MET_CHT_JCIspas.png'
        listing = json.dumps({'near': {'now': [name.format('20261222023000', '20261222000000')], 'ft24': [name.format('20261221190000', '20261221120000')], 'ft48': [name.format('20261221200000', '20261221120000')]}}).encode()

        def get(url):
            if url.endswith('weather_map/data/list.json'):
                return listing, None
            raise OSError(url)
        for hours, why in ((0, 'これからの変化'), (7, '予想図のほうが近い')):  # the forecast is for 12 UTC
            with self.subTest(hours=hours):
                found = {c['id']: c for c in charts.plan(bundle(etd=iso(22, 4 + hours, 50), eta=iso(22, 6 + hours)), at(22, 4), get)}
                self.assertEqual(found['chart:surface-forecast']['candidates'][0][2], at(22, 12))
                self.assertIn(why, found['chart:surface-forecast']['why'])

    def test_helicopter_without_an_altitude_gets_the_low_level_charts(self):
        ids = self.ids(altitude_ft=None, aircraft='helicopter')
        self.assertTrue({'low-fbtk', 'low-fbsn'} <= set(ids))
        self.assertNotIn('section', ids)

    def test_the_way_back_has_its_own_forecast_charts(self):
        back = {'etd': iso(22, 13), 'eta': iso(22, 15), 'altitude_ft': 8000}
        ids = self.ids(**{'return': back})
        self.assertTrue({'section', 'low-fbtk-return', 'low-fbsn-return'} <= set(ids))
        self.assertFalse({'section-return', 'low-fbtk'} & set(ids))
        self.assertEqual(len(ids), len(set(ids)))
        soon = self.ids(**{'return': {'etd': iso(22, 6, 10), 'eta': iso(22, 6, 50)}})  # the same issue shows both ways
        self.assertNotIn('section-return', soon)

    def test_place_without_a_chart_uses_the_nearest_airport(self):
        planned = {c['id']: c for c in charts.plan(bundle(departure='RJTJ', arrival='RJKB'), at(22, 4), offline)}
        self.assertIn('最寄り', planned['chart:aerodrome-RJTT']['why'])  # Iruma has none
        self.assertIn('時系列予報', planned['chart:aerodrome-RJKB']['name'])  # Okinoerabu has the table but no commentary

    def test_detail_charts_need_a_reason(self):
        quiet = {**bundle(), 'attention': []}
        ids = lambda b: {c['id'] for c in charts.plan(b, at(22, 4), offline) if c['level'] == 'detail'}
        self.assertEqual(ids(quiet), set())
        quiet['request']['detail'] = True
        self.assertIn('chart:elements', ids(quiet))

    def test_forecast_nearest_to_the_flight_comes_first(self):
        found = charts.issues(lambda b, o: f'{charts.hour(b)}+{o}', at(22, 4), 3, 2 * 3600, [6, 12], at(22, 6))
        self.assertEqual(found[0], ('00+6', at(22, 0), at(22, 6)))

    def test_an_overwritten_file_is_not_shown_under_a_wrong_time(self):
        chart = {'verify': 24}
        self.assertEqual(charts.settle(chart, at(22, 3), at(22, 0), at(22, 6)), (at(22, 0), at(22, 6)))
        self.assertIsNone(charts.settle(chart, at(21, 3), at(22, 0), at(22, 6)))
        self.assertIsNone(charts.settle(chart, None, at(22, 0), at(22, 6)))

    def test_the_ai_is_told_what_the_printed_dates_mean(self):
        of = lambda cid, base, valid, **more: charts.printed({'id': 'chart:' + cid, 'issued': base, 'valid': valid, **more})
        surface = of('surface-forecast', at(22, 0), at(23, 0))
        self.assertIn('（23日09時）は日本時間', surface)
        self.assertNotIn('UTC', surface)
        self.assertIn('220600UTC＝日本時間 12/22 15:00', of('sigwx', at(22, 0) + 900, at(22, 6)))
        for ahead, side, left, right in ((12, '左', '221200UTC＝日本時間 12/22 21:00', '230000UTC＝日本時間 12/23 09:00'), (24, '右', '221200UTC', '230000UTC'), (36, '左', '231200UTC', '240000UTC'), (48, '右', '231200UTC', '240000UTC')):
            told = of('forecast-500-return', at(22, 0), at(22, 0) + ahead * 3600)
            self.assertLess(told.index('左の列は'), told.index(left))
            self.assertLess(told.index('右の列は'), told.index(right))
            self.assertTrue(told.endswith(f'対象時刻の図は{side}の列。'))
        for nothing in (of('radar', at(22, 0), at(22, 0)), of('discussion', at(22, 0), None), of('spot-stop1-low', at(22, 0), at(22, 6), spot={'lat': 35})):
            self.assertEqual(nothing, '')

    def test_a_document_is_dated_as_its_heading_says(self):
        self.assertEqual(charts.told_issue('短期予報解説資料1 ２０２６年１２月２６日１５時４０分発表\n気象庁'), at(26, 6) + 2400)
        self.assertEqual(charts.told_issue('２０２６年１２月２６日１６時発表'), at(26, 7))
        self.assertIsNone(charts.told_issue('日付なし'))
        self.assertIsNone(charts.told_issue('２０２６年１３月２６日１５時発表'))

        def get(url):
            return (b'%PDF' if 'kaisetsu' in url else png()), at(22, 7) + 60
        b = bundle()
        planned = [c for c in charts.plan(b, at(22, 8), offline) if c['id'] in ('chart:discussion', 'chart:aerodrome-RJTT')]
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(charts, 'to_png'), mock.patch.object(charts, 'drawing'), \
                mock.patch.object(charts, 'pdf_text', return_value='２０２６年１２月２２日１５時４０分発表'):
            found = {c['id']: c for c in charts.collect(planned, b, Path(folder), get)}
        self.assertEqual(charts.when(found['chart:discussion']), '発表 12/22 15:40 JST')
        self.assertEqual(found['chart:discussion']['issued'], at(22, 7) + 60)  # compared with the file on the server later
        self.assertEqual(charts.when(found['chart:aerodrome-RJTT']), '気象庁の更新 12/22 16:01 JST')

    def test_fetch_falls_back_and_says_what_is_missing(self):
        def get(url):
            if 'fxjp106_00' in url:
                raise urllib.error.HTTPError(url, 404, '', {}, None)
            if 'fxjp106_18' in url:  # its 12-hour forecast shows the same hour
                return png(), at(21, 20)
            if 'ADJH01_RJTT' in url:
                return b'<html>', at(22, 3)
            raise OSError
        b = bundle()
        planned = [c for c in charts.plan(b, at(22, 4), offline) if c['id'] in ('chart:section', 'chart:aerodrome-RJTT', 'chart:radar')]
        with tempfile.TemporaryDirectory() as folder:
            found = {c['id']: c for c in charts.collect(planned, b, Path(folder), get, suffix='-x')}
            self.assertTrue((Path(folder) / 'section-x.png').is_file())
        self.assertEqual(found['chart:section']['issued_jst'], '12/22 03:00 JST')
        for name in ('chart:aerodrome-RJTT', 'chart:radar'):
            self.assertFalse(found[name]['available'])
            self.assertTrue(found[name]['note'])
