"""The areas, heights and arrows of the significant weather chart, read from a small drawing with the colours and measures of the real one."""
import math
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from cavok import hazard, point

from . import test_grounding

W, H = hazard.SIZE
CAT, GREY = hazard.AREAS['cat'][0], hazard.AREAS['cb'][0]
HANEDA = point.spot(hazard.FIT, 35.55, 139.78)


class Sheet:
    def __init__(self):
        self.data = bytearray(b'\xff' * W * H * 3)
        for y in range(hazard.FRAME[1], hazard.FRAME[3]):
            self.dot(1185, y, (0, 0, 0))

    def dot(self, x, y, colour):
        at = (int(y) * W + int(x)) * 3
        self.data[at:at + 3] = bytes(colour)

    def line(self, a, b, colour, wide=1):
        for n in range(steps := 2 * int(math.dist(a, b)) + 1):
            x, y = (p + (q - p) * n / steps for p, q in zip(a, b))
            for dx in range(wide):
                for dy in range(wide):
                    self.dot(x + dx, y + dy, colour)

    def area(self, middle, across, high, colour):
        at = lambda n: (middle[0] + across * math.cos(n * math.pi / 90), middle[1] + high * math.sin(n * math.pi / 90))
        for n in range(0, 180, 9):  # dashed
            self.line(at(n), at(n + 5), colour, 3)

    def label(self, x, y, top, base, colour, peaks=1, grey=0):
        """Two numbers, the stroke between them, and the sign of turbulence to the left."""
        for n in range(41):
            self.dot(x + n, y, colour)
        for value, row in ((top, y - 19), (base, y + 5)):
            for place, digit in enumerate(f'{value:03d}'):
                for n, v in enumerate(hazard.DIGITS[int(digit)]):
                    self.dot(x + 6 + round(10.3 * place) + n % 9, row + n // 9, [round(255 - int(v) / 9 * (255 - c)) for c in colour])
        for n in range(peaks):
            self.line((x - 34, y + 6 - 12 * n), (x - 22, y - 6 - 12 * n), colour, 2)
            self.line((x - 22, y - 6 - 12 * n), (x - 10, y + 6 - 12 * n), colour, 2)

    def grey_label(self, x, y, top, base, sign=False):
        """One line of a box of cumulonimbus: the letters CB (here two dark blocks), the numbers, and the stroke."""
        for n in range(41):
            self.dot(x + n, y, GREY)
        for value, row in ((top, y - 17), (base, y + 3)):
            for place, digit in enumerate(f'{value:03d}'):
                for n, v in enumerate(hazard.DIGITS[int(digit)]):
                    self.dot(x + 6 + round(10.3 * place) + n % 9, row + n // 9, [round(255 - int(v) / 9 * (255 - c)) for c in GREY])
        for n in range(12):
            self.line((x - 32 + n, y - 7), (x - 32 + n, y + 6), GREY)

    def storm(self, x, y, colour=(212, 38, 38)):
        """The sign of a thunderstorm as the chart draws it, with its upper left corner here."""
        self.line((x, y), (x, y + 15), colour)
        self.line((x, y), (x + 17, y), colour)
        self.line((x + 17, y), (x + 7, y + 8), colour, 2)
        self.line((x + 7, y + 8), (x + 15, y + 15), colour, 2)

    def png(self):
        chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
        return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(b''.join(b'\0' + self.data[y * W * 3:(y + 1) * W * 3] for y in range(H)), 1)) + chunk(b'IEND', b'')


def drawn():
    """Strong turbulence over Haneda, moderate turbulence far from the route."""
    sheet = Sheet()
    x, y = HANEDA
    sheet.area((x, y), 60, 35, CAT)
    sheet.label(int(x) + 150, int(y) + 90, 170, 90, CAT, peaks=2)
    sheet.line((x + 100, y + 80), (x + 52, y + 30), CAT)
    sheet.area((500, 800), 60, 40, CAT)
    sheet.label(620, 900, 300, 240, CAT)
    sheet.line((575, 890), (530, 845), CAT)
    return sheet


class Reading(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = test_grounding.flown()
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.reading, cls.near = hazard.read(drawn().png(), cls.bundle, Path(cls.folder.name) / 'sigwx.png')
        cls.chart = {'id': 'chart:sigwx', 'available': True, 'valid_jst': '01/02 15:00 JST', 'reading': cls.reading, 'near': cls.near}
        cls.fact = hazard.fact(cls.bundle, [cls.chart])

    def test_the_areas_and_their_heights(self):
        self.assertEqual([a['labels'] for a in sorted(self.reading['areas'], key=lambda a: not a['ways'][0])], [
            [{'what': '乱気流', 'strength': '強', 'top': 170, 'base': 90}], [{'what': '乱気流', 'strength': '並', 'top': 300, 'base': 240}]])
        self.assertEqual((self.reading['heights'], self.reading['all_read']), ([[90, 170], [240, 300]], True))
        self.assertTrue((Path(self.folder.name) / self.near[0]['file']).read_bytes().startswith(b'\x89PNG'))

    def test_what_the_flight_meets(self):
        (met,) = self.fact['met']
        self.assertEqual((met['base'], met['top'], met['level'], met['kind']), (90, 170, 'caution', 'cat'))
        self.assertRegex(met['text'], r'01/02 15:00の予想.*出発地から約\d+NMまでに、乱気流（強）の予想域（FL090〜FL170）があり、上昇中に通る')
        self.assertEqual([p['refs'] for p in hazard.points(self.fact)], [['hazard']])
        low = {**self.bundle, 'request': {**self.bundle['request'], 'altitude_ft': 8500}}
        self.assertEqual(hazard.fact(low, [self.chart])['met'], [])
        none = {**self.bundle, 'request': {**self.bundle['request'], 'altitude_ft': None}}
        self.assertEqual(hazard.fact(none, [self.chart])['met'], [])
        self.assertIn('FL090〜FL170', hazard.fact(none, [self.chart])['texts'][0])

    def clouds(self, *signs):
        """The reading of cumulonimbus over Haneda with these signs, each (x, y) from Haneda, and a colour."""
        sheet, (x, y) = Sheet(), HANEDA
        at = lambda n: (x + 60 * math.cos(n * math.pi / 90), y + 35 * math.sin(n * math.pi / 90))
        for n in range(180):
            sheet.line(at(n), at(n + 1), GREY, 3)
        sheet.grey_label(int(x) + 150, int(y) + 90, 160, 20)
        sheet.line((x + 108, y + 75), (x + 52, y + 30), GREY)
        for dx, dy, *colour in signs:
            sheet.storm(int(x) + dx, int(y) + dy, *colour)
        reading, near = hazard.read(sheet.png(), self.bundle, Path(self.folder.name) / 'storm.png')
        return hazard.fact(self.bundle, [{**self.chart, 'reading': reading, 'near': near}])

    def test_thunderstorms_of_an_area(self):
        from cavok import grounding
        box, inside = (120, 118), (-25, 5)
        for signs in ([box], [inside], [box, inside]):
            fact = self.clouds(*signs)
            self.assertEqual([(l['what'], l['base'], l['top']) for l in fact['areas'][0]['labels']], [('CB', 20, 160), ('雷電', 20, 160)], signs)
            self.assertIn('CB・雷電の予想域（FL020〜FL160）', fact['met'][0]['text'])
        self.assertIn('雷電', hazard.points(fact)[0]['title'])
        self.assertEqual(fact['heights'], [[20, 160]])
        bundle = {**self.bundle, 'facts': [fact]}
        result = lambda text: {'points': [], 'summary': [], 'headline': '', 'route': {'explanation': ''}, 'charts': [], 'study': {'convection': {'text': text}, 'low': {'text': '到着地は落雷に注意します。'}}}
        self.assertEqual([g['study'] for g in grounding.unmet(result('経路にCBの域（FL020〜FL160）があります。'), bundle, [])], ['convection'])
        self.assertEqual(grounding.unmet(result('経路にCBの域（FL020〜FL160）があります。この域には雷の予想もあります。'), bundle, []), [])
        for signs in ([], [(-200, 60)], [(*inside, (255, 0, 0))], [(*inside, (153, 0, 51))]):  # none, one elsewhere, and the red of a low or the purple of turbulence
            self.assertEqual([l['what'] for l in self.clouds(*signs)['areas'][0]['labels']], ['CB'], signs)

    def test_a_chart_that_looks_different_is_not_read(self):
        empty = Sheet()
        empty.data = bytearray(b'\xff' * W * H * 3)
        with self.assertRaises(ValueError):
            hazard.read(empty.png(), self.bundle, Path(self.folder.name) / 'other.png')
        self.assertIsNone(hazard.fact(self.bundle, [{**self.chart, 'reading': None}]))

    def test_a_cruising_level_outside(self):
        label = lambda what, base=20, top=160: {'what': what, 'strength': '', 'base': base, 'top': top}
        middle = lambda labels, feet: hazard.passes(labels, (200, 250), feet, 500)
        self.assertEqual(hazard.CLEAR, '巡航高度は、この予想域の高度の外であり、影響はありません')
        self.assertEqual([middle([label('CB'), label('乱気流')], feet) for feet in (27000, 21000, 20000, 16000, 1500)], [hazard.CLEAR, hazard.CLEAR, hazard.NEAR, hazard.WITHIN, hazard.NEAR])
        self.assertEqual([middle([label('乱気流')], feet) for feet in (17000, 1500)], [hazard.CLEAR, hazard.CLEAR])
        self.assertEqual(hazard.passes([label('CB')], (450, 500), 27000, 500), '降下中に通る可能性があります。' + hazard.CLEAR)

    def test_the_wording_hides_no_wrong_height(self):
        from cavok import grounding
        data = grounding.Data({**self.bundle, 'facts': [*self.bundle['facts'], self.fact]})
        said = lambda text: grounding.examine(text, data, reading=True, hazard=True)
        self.assertEqual(len(said('FL260〜FL370に並の乱気流の域がありますが、巡航高度は、この予想域の高度の外であり、影響はありません。')), 1)
        self.assertEqual(said('FL090〜FL170に強い乱気流の域がありますが、巡航高度は、この予想域の高度の外であり、影響はありません。'), [])

    def test_heights_of_the_text_are_held_against_the_chart(self):
        from cavok import grounding
        said = lambda text, fact=self.fact, **more: [i['sure'] for i in grounding.examine(text, grounding.Data({**self.bundle, 'facts': [*self.bundle['facts'], fact]}), reading=True, **more)]
        wrong = '北日本では、FL260からFL370に並の乱気流（CAT）の域が予想されています。'
        self.assertEqual((said('国内悪天予想図では、' + wrong), said(wrong, hazard=True), said(wrong)), ([True], [True], []))
        self.assertEqual(said('国内悪天予想図では、' + wrong, {**self.fact, 'all_read': False}), [False])
        for right in ('国内悪天予想図では、FL090〜FL170に強い乱気流の域があります。', '国内悪天予想図では、FL240〜FL300に乱気流の域があります。', '国内悪天予想図のジェット軸はFL370で、FL260〜FL370の乱気流に注意します。',
                      'SIGMETではFL260〜FL370に乱気流があり、国内悪天予想図でも確かめます。'):
            self.assertEqual(said(right), [], right)

    def test_strengths_and_heights_in_feet(self):
        from cavok import grounding
        data = grounding.Data({**self.bundle, 'facts': [*self.bundle['facts'], self.fact]})
        said = lambda text: [i['problem'] for i in grounding.examine(text, data, reading=True, hazard=True)]
        self.assertEqual(self.fact['grades'], [[90, 170, '強'], [240, 300, '並']])
        for wrong in ('約35NMまでに乱気流（並、9,000ft〜FL170）の域があります。', '到着地付近の9,000ft〜FL170に、並の乱気流の域があります。', 'FL240〜FL300に乱気流（並〜強）の域があります。', 'FL090〜FL170に乱気流（並から強）の域があります。'):
            self.assertRegex(''.join(said(wrong)), '強さは「.」で', wrong)
        self.assertRegex(said('12,000ft〜FL240に乱気流の域があります。')[0], '予想域はありません')
        for right in ('9,000〜17,000ftに強の乱気流の域があります。', '9,000ft〜FL170に並以上の乱気流の域があります。', 'FL090〜FL170に乱気流（強）、FL240〜FL300に乱気流（並）の域があります。', '乱気流（並）の域があります。',
                      '約35NMまでに乱気流（強、9,000ft〜FL170）、95NM以降にCB・乱気流（並）・着氷（最大FL160まで）の域があります。', '約35NMまでに乱気流（強、9,000ft〜FL170）の域があります。',
                      '1500〜1700に、並の乱気流の域があります。'):
            self.assertEqual(said(right), [], right)

    def test_an_area_no_sentence_tells_is_added(self):
        from cavok import grounding
        bundle = {**self.bundle, 'facts': [self.fact]}
        result = lambda text: {'points': [], 'summary': [], 'headline': '', 'route': {'explanation': ''}, 'charts': [], 'study': {'turbulence': {'text': text}}}
        self.assertEqual([g['study'] for g in grounding.unmet(result('国内悪天予想図では乱気流があります。'), bundle, [])], ['turbulence'])
        for told in ('上昇中にFL090〜FL170の強い乱気流の域を通ります。', '上昇中に9,000〜17,000ftの強い乱気流の域を通ります。', 'FL90から170に乱気流があります。'):
            self.assertEqual(grounding.unmet(result(told), bundle, []), [], told)


if __name__ == '__main__':
    unittest.main()
