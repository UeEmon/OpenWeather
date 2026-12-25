import base64
import datetime as dt
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from cavok import script, aip, flight, notam, routes, swim, tac, taf
from cavok.store import Store
from tests.samples import PLAN, at, datasets, iso

NOW = at(22, 4)
SPACES = 'xmlns:message="http://www.aixm.aero/schema/5.1.1/message" xmlns:event="http://www.aixm.aero/schema/5.1.1/event" xmlns:gml="http://www.opengis.net/gml/3.2" xmlns:aixm="http://www.aixm.aero/schema/5.1.1" xmlns:xlink="http://www.w3.org/1999/xlink"'


def stamp(when):
    return dt.datetime.fromtimestamp(when, dt.timezone.utc).strftime('%y%m%d%H%M')


def aixm(*members):
    return (f'<?xml version="1.0" encoding="UTF-8"?><message:AIXMBasicMessage {SPACES}>' + ''.join(f'<message:hasMember>{m}</message:hasMember>' for m in members) + '</message:AIXMBasicMessage>')


def one(number=1103, location='RJTT', code='QMRLC', text='RWY 16R/34L CLSD', start=NOW - 3600, end=NOW + 86400, kind='N', refers=None, **more):
    fields = {'series': 'H', 'number': number, 'year': 2026, 'type': kind, 'issued': '2026-12-21T00:00:00Z', 'affectedFIR': 'RJJJ', 'selectionCode': code, 'traffic': 'IV', 'purpose': 'NBO', 'scope': 'A',
              'minimumFL': '000', 'maximumFL': '999', 'coordinates': '3533N13947E', 'radius': '005', 'location': location, 'effectiveStart': stamp(start), 'effectiveEnd': stamp(end) if end else 'PERM', 'text': text, **more}
    if refers:
        fields.update(referredSeries='H', referredNumber=refers, referredYear=2026)
    inner = ''.join(f'<event:{k}>{v}</event:{k}>' for k, v in fields.items())
    return aixm(f'<event:Event><event:timeSlice><event:EventTimeSlice><event:textNOTAM><event:NOTAM>{inner}</event:NOTAM></event:textNOTAM></event:EventTimeSlice></event:timeSlice></event:Event>')


def packed(*texts):
    box = io.BytesIO()
    with zipfile.ZipFile(box, 'w') as z:
        for i, text in enumerate(texts):
            z.writestr(f'{i}.xml', text)
    return box.getvalue()


def message(kind, body):
    return f'<?xml version="1.0"?><MassMessage><MsgHeader><MsgInfo><MsgDef>{kind}</MsgDef></MsgInfo></MsgHeader><MsgBody>{body}</MsgBody></MassMessage>'.encode()


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.store = Store(self.folder / 'cavok.db')
        self.addCleanup(routes.use, routes.AIRWAYS)
        clock = mock.patch('time.time', return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def take(self, *files, now=NOW, saved=None):
        return swim.take(self.store, self.folder / 'airways', [(n, r if isinstance(r, bytes) else r.encode(), saved or now) for n, r in files], now)


class Notams(Case):
    def held(self):
        return [n['number'] for n in self.store.read('notam')['notams']]

    def test_zip_and_api_answer_and_message_hold_the_same(self):
        api = json.dumps({'error_info': {'error_code': '0'}, 'data': [{'digitalNotam': [one()]}]})
        for name, raw in (('a.zip', packed(one())), ('a.xml', one()), ('a.json', api), ('m.xml', message('X', base64.b64encode(packed(one())).decode()))):
            self.take((name, raw))
            n, = self.store.read('notam')['notams']
            self.assertEqual((n['number'], n['locations'], n['code'], n['radius_nm']), ('H1103/26', ['RJTT'], 'QMRLC', 5), name)
            self.assertAlmostEqual(n['centre'][0], 35.55)
            self.assertIn('RWY 16R/34L CLSD', n['raw'])

    def test_later_file_replaces_and_a_cancel_removes(self):
        self.take(('a.zip', packed(one(1), one(2), one(3, end=NOW - 60))))
        self.assertEqual(self.held(), ['H0001/26', 'H0002/26'])
        self.take(('b.zip', packed(one(4, kind='R', refers=1), one(5, kind='C', refers=2))))
        self.assertEqual(self.held(), ['H0004/26'])
        self.take(('c.zip', packed(one(6))), now=NOW + 7200)  # another sitting
        self.assertEqual(self.held(), ['H0006/26'])
        with self.assertRaisesRegex(ValueError, '前に保存'):
            self.take(('d.zip', packed(one(1))), now=NOW + 7300, saved=NOW)

    def test_what_cannot_be_read_is_said(self):
        told = self.take(('a.zip', packed(one(1), one(2, text=''))))
        self.assertIn('読み取れなかったものが1件', told[-1])
        for name, raw in (('x.pdf', b'%PDF'), ('x.xml', b'<AIXMBasicMessage'), ('x.json', '{"error_info":{"error_code":"14"}}')):
            with self.assertRaises(ValueError, msg=name):
                self.take((name, raw))
        self.assertEqual(self.held(), ['H0001/26'])

    def bundle(self, *texts, saved=None, **plan):
        self.take(('a.zip', packed(*texts)), saved=saved)
        for kind, data in datasets().items():
            self.store.save(kind, data)

        def offline(url):
            raise OSError
        return flight.gather(self.store.read, flight.validate({**PLAN, **plan}), offline)

    def test_only_what_touches_the_flight_is_shown(self):
        area = {'code': 'QWMLW', 'location': 'RJJJ', 'scope': 'W', 'radius': '020'}
        b = self.bundle(one(1), one(2, 'RJFF'), one(3, start=NOW + 86400, end=NOW + 90000), one(4, coordinates='3700N14000E', **area), one(5, coordinates='2600N12700E', **area),
                        one(6, coordinates='3700N14000E', **{**area, 'maximumFL': '100'}), one(7, code='QFAXX'), one(8, schedule='SR/SS'), one(9, code='QOBCE', text='CRANE'))
        self.assertEqual([(n['number'][:5], n['place'], n['level']) for n in b['notams']],
                         [('H0001', 'departure', 'warning'), ('H0008', 'departure', 'warning'), ('H0007', 'departure', 'caution'), ('H0009', 'departure', None), ('H0004', 'route', 'caution')])
        top = next(p for p in b['attention'] if '滑走路の閉鎖' in p['title'])
        self.assertEqual((top['level'], top['place']), ('warning', '出発 RJTT'))
        self.assertTrue(set(top['refs']) <= {f['id'] for f in b['facts']})

    def test_a_closure_with_a_schedule_is_not_a_warning_by_itself(self):
        b = self.bundle(one(1, schedule='SR/SS'))
        self.assertEqual(next(p for p in b['attention'] if 'NOTAM' in p['title'])['level'], 'caution')

    def test_schedules_as_they_are_written(self):
        day = lambda month, d, h=0, m=0, year=2026: int(dt.datetime(year, month, d, h, m, tzinfo=dt.timezone.utc).timestamp())
        hours = lambda text, start=day(12, 7): notam.hours(text, start, day(12, 9))
        self.assertEqual(hours('08 10-11 1530/2130'), [(day(12, d, 15, 30), day(12, d, 21, 30)) for d in (8, 10, 11)])
        self.assertEqual(hours('NOV 30-DEC 02 2300/0800', day(11, 30)), [(day(11, 30, 23), day(12, 1, 8)), (day(12, 1, 23), day(12, 2, 8)), (day(12, 2, 23), day(12, 3, 8))])
        self.assertEqual(hours('DEC 31 0200/1500 2027 JAN 01 0200/1400'), [(day(12, 31, 2), day(12, 31, 15)), (day(1, 1, 2, year=2027), day(1, 1, 14, year=2027))])
        self.assertEqual(hours('0000/0600 1000/1300')[2:4], [(day(12, 8), day(12, 8, 6)), (day(12, 9), day(12, 9, 6))])
        for other in ('MON-FRI 0100/0500', 'SR/SS', 'H24', '32 0100/0200', '10-', '05 07'):
            self.assertIsNone(hours(other), other)

    def test_a_schedule_decides_whether_it_matters(self):
        b = self.bundle(one(1, schedule='0300/0600'), one(2, schedule='1200/1500'), one(3, 'RJSK', schedule='MON-FRI 0300/0600'))
        self.assertEqual([(n['number'][:5], n['in_hours']) for n in b['notams']], [('H0001', True), ('H0002', False), ('H0003', None)])
        self.assertEqual([(p['level'], p['place'], p['refs']) for p in b['attention'] if '滑走路の閉鎖' in p['title']], [('warning', '出発 RJTT', ['notam:H0001-26']), ('caution', '到着 RJSK', ['notam:H0003-26'])])

    def test_an_aerodrome_counts_at_its_own_times(self):
        hours = lambda *texts, **plan: [n['in_hours'] for n in self.bundle(*texts, **plan)['notams']]
        self.assertEqual(hours(one(1, schedule='0615/0900')), [False])  # Tokyo is left at 04:50
        self.assertEqual(hours(one(1, 'RJSK', schedule='0615/0900')), [True])  # Akita is reached at 06:00
        self.assertEqual(hours(one(1, 'RJSK', schedule='0300/0445')), [False])
        self.assertEqual(hours(one(1, schedule='0615/0900'), arrival='RJTT', waypoints=[{'lat': 36, 'lon': 140, 'name': 'A'}]), [True])  # back to the same place

    def test_the_video_tells_what_is_in_force_around_departure_and_arrival(self):
        b = self.bundle(one(1), one(2, code='QICAS', text='ILS RWY 34R U/S', start=NOW + 86400, end=NOW + 90000), one(3, start=NOW + 3 * 3600, text='RWY 05 CLSD'), one(4, schedule='0615/0900', text='RWY 22 CLSD'),
                        one(5, code='QOBCE', text='CRANE'), one(6, code='QOBCE', text='CRANE'), one(7, 'RJSK', code='QICAS', text='ILS RWY 28 U/S', schedule='0500/0700'), one(8, 'RJSK', schedule='SR/SS', text='RWY 10/28 CLSD'))
        told = script.notams(b, 2)
        self.assertEqual([[(h[0]['what'], len(h)) for h in p['told']] for p in told], [[('滑走路16R/34Lの閉鎖', 1), ('障害物の設置', 2)], [('滑走路10/28の閉鎖', 1), ('滑走路28のILSの停止', 1)]])
        words = script.notam_words(told)
        self.assertEqual(words[1:3], ['出発の羽田は、滑走路16R/34Lの閉鎖、23日13:00までです。', '障害物の設置が2件、23日13:00までです。'])
        self.assertIn('原文で確かめて', words[3])
        self.assertIn('22日16:00までです', words[4])  # the hours of its schedule, in Japan's time
        self.assertEqual([p['more'] for p in script.notams(b, 1)], [2, 1])

    def test_nothing_is_told_as_none_without_a_file(self):
        b = self.bundle(one(1, 'RJFF'))
        self.assertIn('かかるものがありません', script.notam_words(script.notams(b, 2))[1])
        self.assertIsNone(script.notams({**b, 'facts': []}, 2))

    def test_old_and_missing_files_are_said(self):
        b = self.bundle(one(1), saved=NOW - 4 * 3600)
        self.assertTrue(any('古く' in p['title'] for p in b['attention']))
        found, facts, _ = notam.brief(None, {}, [])
        self.assertEqual((found, facts[0]['available']), ([], False))


class Weather(Case):
    def test_reports_join_the_collected_ones(self):
        for kind, data in datasets().items():
            self.store.save(kind, data)
        body = '<MetInf><loc>RJTT</loc><bshEditDateTime>202612220430</bshEditDateTime><orgnData>METAR RJTT 220430Z 34020G32KT 0800 FG VV002 05/05 Q1001=</orgnData></MetInf>'
        self.take(('m.xml', message('FYV00105', body)))
        got = self.store.read('metar')['latest']
        self.assertEqual((got['RJTT']['wspd'], got['RJTT']['wgst'], taf.observed(got['RJTT'])), (20, 32, 'IMC'))
        self.assertIn('RJSK', got)
        self.store.save('metar', {'latest': {'RJTT': {**datasets()['metar']['latest']['RJTT'], 'obsTime': at(22, 5)}}})
        self.assertEqual(self.store.read('metar')['latest']['RJTT']['wspd'], 6)  # the newer one wins

    def test_taf_groups(self):
        got = tac.forecast('TAF RJTT 220505Z 2206/2312 34010KT 9999 FEW030 TEMPO 2208/2210 3000 -SHRA BKN008 BECMG 2212/2214 18015G25KT', 'RJTT', at(22, 5))
        self.assertEqual((got['validTimeFrom'], got['validTimeTo']), (at(22, 6), at(23, 12)))
        self.assertEqual([f.get('fcstChange') for f in got['fcsts']], [None, 'TEMPO', 'BECMG'])

    def test_sigmet_ring_and_cancel(self):
        text = 'RJJJ SIGMET P01 VALID 220400/220800 RJTD- RJJJ FUKUOKA FIR SEV TURB FCST WI N3400 E13500 - N3400 E13700 - N3600 E13700 - N3600 E13500 - N3400 E13500 FL200/380 MOV E 20KT NC='
        got = tac.sigmet(text, at(22, 4), [])
        self.assertEqual((got['hazard'], got['base'], got['top'], got['validTimeTo']), ('TURB', 20000, 38000, at(22, 8)))
        self.assertGreaterEqual(len(got['coords']), 4)
        body = lambda t: f'<A><bshEditDateTime>202612220400</bshEditDateTime><orgnData>{t}</orgnData></A>'
        self.take(('m.xml', message('FYV00112', body(text))))
        self.assertEqual(len(self.store.read('sigmet')['sigmets']), 1)
        self.take(('m.xml', message('FYV00112', body('RJJJ SIGMET P02 VALID 220500/220800 RJTD- RJJJ FUKUOKA FIR CNL SIGMET P01 220400/220800='))))
        self.assertEqual(self.store.read('sigmet')['sigmets'], [])


def kml(rows):
    marks = ''.join('<Placemark><description><![CDATA[<table><tr><td>x</td></tr>' + ''.join(f'<tr><td>{k}</td><td>{v}</td></tr>' for k, v in row.items())
                    + ']]></description><LineString><coordinates>' + ' '.join(f'{lon},{lat},0' for lat, lon in line) + '</coordinates></LineString></Placemark>' for row, line in rows)
    return f'<kml xmlns="http://www.opengis.net/kml/2.2"><Document>{marks}</Document></kml>'


class Airways(Case):
    def files(self, day='20261224', segments=None):
        """The four files, made from the data in use."""
        lines, points = [], routes.POINTS
        for a, b, airway, base, one_way in segments or routes.AIRWAYS['segments']:
            ends = points[a], points[b]
            lines.append(({'DESIGNATOR': airway, 'MEA': f'{base}FT', 'TRUE_TR': aip.track(*ends) % 360, 'MAG_TR': '', 'R_TRUE_TR': '' if one_way else aip.track(*ends[::-1]) % 360, 'R_MAG_TR': ''}, ends))
        fixes = [({'NAME_CODE': n}, [p]) for n, p in points.items()]
        return [(f'{kind}_EFF{day}.kml', kml(rows)) for kind, rows in zip(aip.KML_KINDS, (lines[:5], lines[5:], fixes[:5], fixes[5:]))]

    def test_next_cycle_waits_for_its_day(self):
        first = dt.date.fromisoformat(routes.AIRWAYS['from'])
        following, held = first + aip.CYCLE, routes.AIRWAYS['segments']
        noon = lambda d: dt.datetime(d.year, d.month, d.day, 3, tzinfo=dt.timezone.utc).timestamp()
        told = self.take(*self.files(following.strftime('%Y%m%d')), now=noon(first))
        self.assertIn('自動で切り替わります', told[0])
        self.assertEqual(routes.AIRWAYS['from'], first.isoformat())
        routes.refresh(self.folder / 'airways', noon(following))
        self.assertEqual(routes.AIRWAYS['from'], following.isoformat())
        self.assertEqual(sorted(routes.AIRWAYS['segments'])[:3], sorted(held)[:3])

    def test_wrong_files_change_nothing(self):
        whole = self.files(segments=routes.AIRWAYS['segments'][:20])
        for files in (whole[:3], [*whole[:3], (whole[3][0].replace('1224', '1126'), whole[3][1])], whole, [(n.replace('20261224', '20261225'), r) for n, r in whole]):
            with self.assertRaises(ValueError):
                self.take(*files)
        self.assertFalse(list(self.folder.glob('airways/*.json')))

    def test_aixm_points_and_changes(self):
        life = lambda day: f'<gml:validTime><gml:TimePeriod><gml:beginPosition>{day}T00:00:00Z</gml:beginPosition><gml:endPosition/></gml:TimePeriod></gml:validTime>'

        def item(kind, name, *slices):
            return f'<aixm:{kind}><gml:identifier>{name}</gml:identifier>' + ''.join(
                f'<aixm:timeSlice><aixm:{kind}TimeSlice>{life(day)}<aixm:interpretation>{how}</aixm:interpretation><aixm:sequenceNumber>{i + 1}</aixm:sequenceNumber>{body}</aixm:{kind}TimeSlice></aixm:timeSlice>'
                for i, (how, day, body) in enumerate(slices)) + f'</aixm:{kind}>'
        spot = lambda name, lat, lon: f'<aixm:designator>{name}</aixm:designator><aixm:location><aixm:Point srsName="urn:ogc:def:crs:EPSG::4326"><gml:pos>{lat} {lon}</gml:pos></aixm:Point></aixm:location>'
        end = lambda key, to: f'<aixm:{key}><aixm:EnRouteSegmentPoint><aixm:pointChoice_fixDesignatedPoint xlink:href="urn:uuid:{to}"/></aixm:EnRouteSegmentPoint></aixm:{key}>'
        mea = lambda n: f'<aixm:minimumEnrouteAltitude uom="FL">{n}</aixm:minimumEnrouteAltitude>'
        text = aixm(item('DesignatedPoint', 'p1', ('BASELINE', '2026-01-01', spot('AAAAA', 35, 135))), item('DesignatedPoint', 'p2', ('BASELINE', '2026-01-01', spot('BBBBB', 36, 136))),
                    item('Route', 'r1', ('BASELINE', '2026-01-01', '<aixm:designatorSecondLetter>Y</aixm:designatorSecondLetter><aixm:designatorNumber>12</aixm:designatorNumber>')),
                    item('RouteSegment', 's1', ('BASELINE', '2026-01-01', end('start', 'p1') + end('end', 'p2') + mea(90) + '<aixm:routeFormed xlink:href="urn:uuid:r1"/><aixm:trueTrack>40</aixm:trueTrack>'),
                         ('PERMDELTA', '2027-01-21', mea(110))))
        found = swim.Found(NOW)
        swim.aixm(io.BytesIO(text.encode()), found)
        starts = aip.covered(found.features, dt.date(2026, 12, 30))
        self.assertEqual([d.isoformat() for d in starts], ['2026-12-24', '2027-01-21'])
        self.assertEqual([aip.from_aixm(found.features, d)['segments'] for d in starts], [[['AAAAA', 'BBBBB', 'Y12', 9000, True]], [['AAAAA', 'BBBBB', 'Y12', 11000, True]]])


if __name__ == '__main__':
    unittest.main()
