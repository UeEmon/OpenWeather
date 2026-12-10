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
