"""Ratings of a document's parts, faults and wishes, and who may read and handle them."""
from unittest import mock

from cavok import feedback
from cavok.documents import write_json
from tests.samples import PLAN
from tests.test_users import ANN, BOB, Site

BY = {'label': 'Claude', 'model': 'test-model'}
POINT = {'title': '到着時の低い雲', 'analysis': '雲が低い。', 'when': '15時', 'impact': '', 'check': '代替地'}
DOCUMENT = {'airports': {'departure': {'name': '東京'}, 'arrival': {'name': '秋田'}}, 'charts': [{'id': 'chart:radar', 'name': 'レーダー'}],
            'result': {'headline': '見出し', 'summary': ['要点'], 'points': [POINT], 'airports': [{'role': 'arrival', 'explanation': '到着の説明'}], 'route': None,
                       'charts': [{'id': 'chart:radar', 'finding': '雨', 'impact': '注意'}], 'by': BY}}


class Told(Site):
    def setUp(self):
        super().setUp()
        self.admin = self.start()
        (_, self.ann), (_, self.bob) = self.join(ANN, self.admin), self.join(BOB, self.admin)
        made = self.call('/api/documents', PLAN, self.ann)[1]
        self.did = made['id']
        self.folder = self.app.documents.root / self.did
        write_json(self.folder / 'document.json', {**DOCUMENT, 'request': made['request']})
        write_json(self.folder / 'chat.json', [{'question': '揺れる？', 'answer': '揺れます。', 'at': '2026-12-22T13:00:00+09:00', 'by': BY}])
        self.app.documents.status(self.did, step='done')

    def rate(self, who, target='point-0', verdict='bad', **more):
        return self.call(f'/api/documents/{self.did}/feedback', {'target': target, 'verdict': verdict, **more}, who)

    def items(self, who):
        return self.call('/api/feedback', cookie=who)[1]['items']

    def test_a_rating_keeps_the_words_after_the_document_is_gone(self):
        code, data, _ = self.rate(self.ann, reasons=['unclear', 'wrong'], comment='雲底が違う')
        self.assertEqual((code, data['rated']['point-0']['reasons']), (200, ['wrong', 'unclear']))
        self.assertEqual(self.call(f'/api/documents/{self.did}/feedback', cookie=self.ann)[1], data)
        self.assertEqual(self.call(f'/api/documents/{self.did}/feedback', cookie=self.admin)[1], {'rated': {}})  # each person's own
        self.assertEqual(self.call(f'/api/documents/{self.did}/delete', {}, self.ann)[0], 200)
        item, = self.items(self.admin)
        self.assertEqual((item['by'], item['title'], item['quote'], item['made_by'], item['open_document'], item['flight'], item['reasons']),
                         (ANN, '注意点「到着時の低い雲」', '雲が低い。\n15時\n代替地', 'Claude（test-model）', False, '東京 → 秋田　12/22 13:50', ['事実と違う', '分かりにくい']))

    def test_a_new_rating_replaces_the_old_one(self):
        self.rate(self.ann, comment='x')
        fid = self.items(self.admin)[0]['id']
        self.call(f'/api/feedback/{fid}/state', {'state': 'done', 'reply': '直しました'}, self.admin)
        self.rate(self.ann, comment='まだ違う')
        item, = self.items(self.admin)
        self.assertEqual((item['state'], item['comment']), ('new', 'まだ違う'))
        self.rate(self.ann, verdict='good', reasons=['wrong'])
        item, = self.items(self.admin)
        self.assertEqual((item['state'], item['reasons']), ('done', []))  # praise without a word needs no work

    def test_every_part_that_has_words(self):
        for target in ('overall', 'point-0', 'airport-arrival', 'chart-chart:radar', 'answer-2026-12-22T13:00:00+09:00'):
            self.assertEqual(self.rate(self.ann, target)[0], 200, target)
        for target in ('', None, 5, 'point-1', 'point--1', 'point-x', 'airport-departure', 'airport-x', 'route', 'chart-x', 'answer-x', 'x'):
            self.assertEqual(self.rate(self.ann, target)[0], 400, target)
        self.app.documents.status(self.did, step='analysing')
        self.assertEqual(self.rate(self.ann)[0], 400)  # these words are still replaced

    def test_wrong_input(self):
        for more in ({'verdict': 'x'}, {'verdict': []}, {'reasons': 'wrong'}, {'reasons': ['x']}, {'reasons': [{}]}, {'comment': 5}, {'comment': 'x' * 2001}):
            self.assertEqual(self.rate(self.ann, **more)[0], 400, more)
        for body in ([], {}, {'kind': 'rating', 'title': 'x', 'comment': 'x'}, {'kind': [], 'title': 'x', 'comment': 'x'}, {'kind': 'fault', 'title': ' ', 'comment': 'x'}, {'kind': 'fault', 'title': 'x'}):
            self.assertEqual(self.call('/api/feedback', body, self.ann)[0], 400, body)
        self.assertEqual(self.call('/api/feedback', {'kind': 'fault', 'title': 'x', 'comment': 'a\ud800b'}, self.ann)[0], 201)

    def test_faults_and_wishes_get_a_state_and_a_reply(self):
        self.assertEqual(self.call('/api/feedback', {'kind': 'fault', 'title': '押せない', 'comment': 'ボタンが動かない', 'screen': '/charts'}, self.ann)[0], 201)
        code, data, _ = self.call('/api/feedback', {'kind': 'wish', 'title': '並べ替え', 'comment': '日付順'}, self.ann)
        self.assertEqual((code, data['open'], data['admin']), (201, {'rating': 0, 'fault': 1, 'wish': 1}, False))
        fid = data['items'][1]['id']
        self.assertEqual(self.call(f'/api/feedback/{fid}/state', {'state': 'x'}, self.admin)[0], 400)
        self.assertEqual(self.call('/api/feedback/999/state', {'state': 'done'}, self.admin)[0], 400)
        self.assertEqual(self.call(f'/api/feedback/{fid}/state', {'state': 'done', 'reply': '直しました'}, self.admin)[1]['open']['fault'], 0)
        self.assertEqual([(i['state'], i['reply'], i['by']) for i in self.items(self.ann)], [('new', '', None), ('done', '直しました', None)])

    def test_who_may_see_and_handle(self):
        self.rate(self.ann)
        fid = self.items(self.ann)[0]['id']
        self.assertEqual(self.call('/api/feedback')[0], 401)
        self.assertEqual(self.items(self.bob), [])
        self.assertEqual(self.rate(self.bob)[0], 404)
        self.assertEqual(self.call(f'/api/documents/{self.did}/feedback', cookie=self.bob)[0], 404)
        self.assertEqual(self.call(f'/api/feedback/{fid}/state', {'state': 'done'}, self.ann)[0], 403)
        self.assertEqual(self.call(f'/api/feedback/{fid}/delete', {}, self.bob)[0], 400)
        self.assertEqual(self.call(f'/api/feedback/{fid}/delete', {}, self.ann)[1]['items'], [])

    def test_pages_and_limit(self):
        with mock.patch.object(feedback, 'PAGE', 2), mock.patch.object(feedback, 'PER_HOUR', 3):
            codes = [self.call('/api/feedback', {'kind': 'wish', 'title': str(n), 'comment': 'x'}, self.ann)[0] for n in range(4)]
            self.assertEqual(codes, [201, 201, 201, 429])
            first = self.call('/api/feedback', cookie=self.ann)[1]
            rest = self.call(f"/api/feedback?before={first['items'][-1]['id']}", cookie=self.ann)[1]
        self.assertEqual([[i['title'] for i in p['items']] + [p['more']] for p in (first, rest)], [['2', '1', True], ['0', False]])
