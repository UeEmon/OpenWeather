import test from 'node:test';
import assert from 'node:assert/strict';
import {parseWaypoints} from '../briefing.js';

test('waypoints parse name, latitude and longitude per line', () => {
  assert.deepEqual(parseWaypoints('KEC,34.5,135.5\n\n 伊豆 大島 34.75 139.36 '), [
    {name: 'KEC', lat: 34.5, lon: 135.5}, {name: '伊豆 大島', lat: 34.75, lon: 139.36}]);
  assert.deepEqual(parseWaypoints(''), []);
});

test('waypoints reject lines without numeric coordinates', () => {
  assert.throws(() => parseWaypoints('KEC,34.5'), /1行目/);
  assert.throws(() => parseWaypoints('A,1,2\nB,north,east'), /2行目/);
});

test('key state shows only where the key comes from and its last characters', async () => {
  const {keyState} = await import('../briefing.js');
  assert.equal(keyState({set: false, source: null, hint: null}), '未設定');
  assert.equal(keyState({set: true, source: 'screen', hint: '…abcd'}), '設定済み（画面で設定・…abcd）');
  assert.equal(keyState({set: true, source: 'env', hint: '…wxyz'}), '設定済み（サーバーの環境ファイル・…wxyz）');
});

test('a finished job shows its video, download link and both planned times', async () => {
  // append() returns undefined as in a browser, so chained calls fail here too
  const element = tag => ({tag, children: [], append(...c) { this.children.push(...c); }});
  globalThis.document = {createElement: element, getElementById: () => null};
  try {
    const {renderJob} = await import('../briefing.js');
    const box = renderJob({id: 'x', step: 'done', step_label: '完了', created_at: '2026-12-22T16:40:04+09:00', duration: 90,
      request: {departure: 'RJTT', arrival: 'RJSK', etd: '2026-12-22T18:00+09:00', eta: '2026-12-22T19:10+09:00'}}, {script: {scenes: [{title: 'a', narration: 'b'}]}});
    const all = e => [e, ...e.children.flatMap(all)];
    const found = all(box);
    assert.equal(found.find(e => e.tag === 'video').src, '/api/v1/briefings/x/video.mp4');
    assert.equal(found.find(e => e.tag === 'a').download, 'briefing-x.mp4');
    assert.match(found[1].textContent, /ETD 12\/22 18:00 JST {2}ETA 12\/22 19:10 JST/);
  } finally { delete globalThis.document; }
});
