import {el, api, icao} from './common.js';
import {JAPAN, draw, latOf, lonOf, tiles, xOf, yOf} from './map.js';

// A map over the whole screen to choose one place: an aerodrome, a registered place, a point of the airways, or anywhere.
const TAP = 24, DRAG = 6, ZOOMS = [4, 14], CLOSE = 8, FIXES = 7;  // FIXES: the zoom from which the points of the airways are shown
const inside = p => p.lat >= JAPAN[0] && p.lat <= JAPAN[2] && p.lon >= JAPAN[1] && p.lon <= JAPAN[3];
const clamp = (v, low, high) => Math.max(low, Math.min(high, v));
let fixes;  // the points of the airways, asked for once

/* start: the place now chosen; stops: the other stops, in order, with null for one that is not complete; at: where the new one goes among them; ends: [departure, arrival] or nulls;
   aerodromes: [{place, name, lat, lon}]. Answers {place, …} for an aerodrome to land at, {name, lat, lon} for a point, or null when it is closed.
   A free point has no name; '' tells that the name of start belongs to the place it leaves. */
export function pickPlace({title, start, stops, at, ends, spots, aerodromes}) {
  const map = draw('svg', {class: 'map', role: 'img', 'aria-label': '地点を選ぶ地図'}), said = el('p', {'aria-live': 'polite'}), use = el('div', {class: 'row'}), kept = new Map();
  const marks = [...aerodromes.map(p => ({...p, kind: 'aerodrome', label: p.name})), ...spots.filter(s => !aerodromes.some(p => p.place === s.code)).map(s => ({name: s.name, lat: s.lat, lon: s.lon, kind: 'spot', label: s.name}))];
  let points = [], chosen = null, view, frame = 0, answer = null, seen = [];

  const size = () => map.getBoundingClientRect();
  const button = (text, act, kind = '') => el('button', {type: 'button', class: 'button' + kind, onclick: act}, text);
  const zoom = step => { const {width, height} = size(); scale(step, width / 2, height / 2); };
  const dialog = el('dialog', {class: 'pick', 'aria-label': title}, el('div', {class: 'bar'}, el('p', {}, el('b', {}, title)), button('閉じる', () => dialog.close())),
    el('div', {class: 'frame'}, map, el('div', {class: 'zoom'}, el('button', {type: 'button', class: 'button plain', 'aria-label': '地図を拡大', onclick: () => zoom(1)}, '＋'), el('button', {type: 'button', class: 'button plain', 'aria-label': '地図を縮小', onclick: () => zoom(-1)}, '−')),
      el('p', {class: 'credit'}, '背景：国土地理院 淡色地図')),
    el('div', {class: 'choice-made'}, said, use));

  // the map

  function fit(all) {
    const {width, height} = size(), lats = all.map(p => p.lat), lons = all.map(p => p.lon), [south, north, west, east] = [Math.min(...lats), Math.max(...lats), Math.min(...lons), Math.max(...lons)];
    let z = CLOSE;
    while (z > ZOOMS[0] && (xOf(east, z) - xOf(west, z) > width - 90 || yOf(south, z) - yOf(north, z) > height - 90)) z--;
    view = {z, x: (xOf(west, 0) + xOf(east, 0)) / 2, y: (yOf(south, 0) + yOf(north, 0)) / 2};  // the centre at zoom 0
  }

  function move(next) {
    view = {z: clamp(next.z, ...ZOOMS), x: clamp(next.x, xOf(JAPAN[1], 0), xOf(JAPAN[3], 0)), y: clamp(next.y, yOf(JAPAN[2], 0), yOf(JAPAN[0], 0))};
    frame ||= requestAnimationFrame(() => { frame = 0; paint(); });
  }

  function scale(step, px, py) {  // closer or farther, with the place under px, py staying there
    const {width, height} = size(), z = clamp(view.z + step, ...ZOOMS), shift = 1 / 2 ** view.z - 1 / 2 ** z;
    move({z, x: view.x + (px - width / 2) * shift, y: view.y + (py - height / 2) * shift});
  }

  function paint() {
    const {width: w, height: h} = size(), {z} = view, ox = view.x * 2 ** z - w / 2, oy = view.y * 2 ** z - h / 2, on = p => [xOf(p.lon, z) - ox, yOf(p.lat, z) - oy];
    if (!w) return;
    map.setAttribute('viewBox', `0 0 ${w} ${h}`);
    const out = tiles(z, ox, oy, w, h, kept), taken = [], names = [];
    const name = (text, x, y, big) => {  // left out where it would cover another name
      const half = text.length * (big ? 7.5 : 6), box = [x - half, y - 24, x + half, y - 6];
      if (taken.some(t => box[0] < t[2] && box[2] > t[0] && box[1] < t[3] && box[3] > t[1])) return;
      taken.push(box);
      names.push(draw('text', {x, y: y - 10, class: big ? 'name big' : 'name'}, text));
    };
    const way = [ends[0], ...stops.slice(0, at), chosen || start, ...stops.slice(at), ends[1]].filter(Boolean);
    if (way.length > 1) out.push(draw('polyline', {points: way.map(p => on(p).join()).join(' '), class: 'way'}));
    if (chosen) { const [x, y] = on(chosen); name(chosen.label, x, y - 8, true); }
    ends.filter(Boolean).forEach(p => name(p.name, ...on(p), true));
    stops.forEach((p, i) => p && name(p.name || `経由地${i + 1}`, ...on(p), true));
    seen = [...marks, ...(z >= FIXES ? points : [])].map(p => [...on(p), p]).filter(([x, y]) => x > -20 && y > -20 && x < w + 20 && y < h + 20);
    for (const [cx, cy, p] of seen) {
      out.push(draw('circle', {cx, cy, r: p.kind === 'fix' ? 3.5 : z < 6 ? 4 : 6, class: p.kind}));
      if (z >= (p.kind === 'fix' ? FIXES + 1 : 6)) name(p.label, cx, cy);
    }
    for (const p of stops.filter(Boolean)) { const [cx, cy] = on(p); out.push(draw('circle', {cx, cy, r: 7, class: 'point'})); }
    for (const p of ends.filter(Boolean)) { const [cx, cy] = on(p); out.push(draw('circle', {cx, cy, r: 7, class: 'end'})); }
    if (chosen) { const [x, y] = on(chosen); out.push(draw('circle', {cx: x, cy: y, r: 13, class: 'halo'}), draw('circle', {cx: x, cy: y, r: 5, class: 'here'})); }
    map.replaceChildren(...out, ...names);
  }

  // the choice

  const official = () => start && [...marks, ...points].some(p => p.name === start.name);

  function choose(p) {
    chosen = p;
    const done = value => () => { answer = value; dialog.close(); }, {name, lat, lon} = p, where = `${lat.toFixed(4)}, ${lon.toFixed(4)}`;
    said.replaceChildren(el('b', {}, p.label), ` ${p.place && icao(p.place) ? icao(p.place) + ' ' : ''}${{fix: '航空路の地点 ', spot: '登録した地点 '}[p.kind] || ''}${p.kind ? where : ''}`);
    use.replaceChildren(...(p.place ? [button('着陸する経由地にする', done({place: p.place}), ' main'), button('上空の地点にする', done({name: name.slice(0, 20), lat, lon}))]
      : [button('この地点にする', done({name: p.kind ? name : official() ? '' : undefined, lat, lon}), ' main')]));
    paint();
  }

  function tap(x, y) {
    const near = seen.map(([px, py, p]) => [Math.hypot(px - x, py - y), p]).filter(([d]) => d <= TAP).sort((a, b) => a[0] - b[0])[0];
    if (near) return choose(near[1]);
    const {width, height} = size(), round = v => +v.toFixed(4), z = view.z;
    const p = {lat: round(latOf(view.y * 2 ** z + y - height / 2, z)), lon: round(lonOf(view.x * 2 ** z + x - width / 2, z))};
    if (inside(p)) choose({...p, label: `${p.lat.toFixed(4)}, ${p.lon.toFixed(4)}`});
  }

  // one finger moves the map, two bring it closer, and a tap chooses

  const fingers = new Map();
  let moved = false;
  const middle = () => { const all = [...fingers.values()], [a, b = a] = all; return {x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, apart: Math.hypot(a.x - b.x, a.y - b.y)}; };
  const local = event => { const box = size(); return {x: event.clientX - box.left, y: event.clientY - box.top}; };
  map.onpointerdown = event => {
    if (event.button || fingers.size === 2) return;
    if (!fingers.size) moved = false; else moved = true;
    const p = local(event);
    fingers.set(event.pointerId, {...p, from: p});
    map.setPointerCapture(event.pointerId);
  };
  map.onpointermove = event => {
    const finger = fingers.get(event.pointerId), p = local(event);
    if (!finger || !moved && Math.hypot(p.x - finger.from.x, p.y - finger.from.y) < DRAG) return;
    moved = true;
    const before = middle();
    Object.assign(finger, p);
    const after = middle();
    move({...view, x: view.x - (after.x - before.x) / 2 ** view.z, y: view.y - (after.y - before.y) / 2 ** view.z});
    if (before.apart > 10 && after.apart > 10) scale(Math.log2(after.apart / before.apart), after.x, after.y);
  };
  map.onpointercancel = event => { fingers.delete(event.pointerId); };
  map.onpointerup = event => {
    const finger = fingers.get(event.pointerId);
    fingers.delete(event.pointerId);
    if (finger && !fingers.size && !moved) tap(finger.x, finger.y);
  };
  map.addEventListener('wheel', event => { event.preventDefault(); const {x, y} = local(event); scale(clamp(-event.deltaY * (event.deltaMode ? 0.05 : 0.004), -1, 1), x, y); }, {passive: false});

  return new Promise(resolve => {
    const watch = new ResizeObserver(() => view && paint());
    dialog.addEventListener('close', () => { watch.disconnect(); dialog.remove(); resolve(answer); });
    document.body.append(dialog);
    dialog.showModal();
    const around = start ? [start] : [...ends, ...stops].filter(p => p && inside(p));
    fit(around.length ? around : [{lat: 31, lon: 130}, {lat: 44, lon: 144}]);
    said.textContent = '飛行場や地点の印を押すと、それを選びます。印のない所を押すと、その位置を選びます。拡大すると、航空路の地点も出ます。';
    if (start) choose(marks.find(p => start.place ? p.place === start.place : p.kind === 'spot' && p.name === start.name && p.lat === start.lat) || {...start, place: undefined, label: start.name});
    watch.observe(map);
    const show = found => { points = Object.entries(found).map(([name, [lat, lon]]) => ({name, lat, lon, kind: 'fix', label: name})); if (view && dialog.open) paint(); };
    (fixes ||= api('airways').then(a => a.points)).then(show, () => { fixes = null; });  // the map works without them
  });
}
