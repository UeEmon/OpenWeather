import {el, api, failure} from './common.js';

// The route part of the plan: candidates along the airways, a map, and changes to a part of the chosen route.
const RAD = Math.PI / 180, SVG = 'http://www.w3.org/2000/svg', LETTERS = 'ABCDEFGH';
const TAP = 24, DRAG = 6, NEAR_KM = 150, ZOOMS = [4, 8], JAPAN = [20, 122, 46, 154], LATE = 10;
const xOf = (lon, z) => (lon + 180) / 360 * 256 * 2 ** z;
const yOf = (lat, z) => { const s = Math.sin(lat * RAD); return (0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)) * 256 * 2 ** z; };
const km = (a, b) => 12742 * Math.asin(Math.sqrt(Math.min(1, Math.sin((b.lat - a.lat) * RAD / 2) ** 2 + Math.cos(a.lat * RAD) * Math.cos(b.lat * RAD) * Math.sin((b.lon - a.lon) * RAD / 2) ** 2)));
const plain = name => name.normalize('NFKC').replace(/\s+/g, '').toLowerCase();
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function draw(tag, props, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(props)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

const hours = m => m >= 60 ? `${Math.floor(m / 60)}時間${m % 60 ? `${m % 60}分` : ''}` : `${m}分`;
const wind = kt => Math.abs(kt) < 3 ? '風の影響は小' : `${kt > 0 ? '追い風' : '向かい風'}${Math.abs(kt)}kt`;
const staying = r => r.waypoints.reduce((sum, p) => sum + (p.hold_min || 0), 0);
const numbers = r => [`${r.distance_nm}NM`, r.minutes !== null && `約${hours(r.minutes)}${staying(r) ? `（経由地の${hours(staying(r))}を含む）` : ''}`, r.tailwind_kt !== null && wind(r.tailwind_kt)].filter(Boolean).join('　');

function flags(r, planned) {
  const out = [];
  if (planned && r.minutes > planned + LATE) out.push(['caution', `予定は${hours(planned)}で、目安より短い`]);
  if (r.sigmets === null) out.push(['unknown', 'SIGMETは未取得']);
  else if (r.sigmets.length) out.push(['warning', `SIGMET ${[...new Set(r.sigmets)].join('・')}`]);
  if (r.shear_kt >= 12) out.push([r.shear_kt >= 17 ? 'warning' : 'caution', `鉛直シアー ${r.shear_kt}kt/1,000ft`]);
  if (r.icing) out.push(['caution', '着氷しやすい気温と湿り']);
  return out.map(([level, text]) => el('span', {class: 'level ' + level}, text));
}

/* plan(): the plan with only the places it names as waypoints (those have hold_min and stay in every route), or an error when it is not complete; place(role): {name, lat, lon} of an end; id: for the names of this part's fields; spots(): the operator's own names for places. */
export function routePlanner(root, position, plan, place, id, spots) {
  let network = null, found = [], areas = [], chosen = null, history = [], key = '', turn = 0, waiting = Promise.resolve(), view = null, offers = [];
  const message = el('div', {'aria-live': 'polite'}), list = el('div', {class: 'routes', role: 'radiogroup', 'aria-label': 'ルート候補'}), map = draw('svg', {class: 'map', role: 'img', 'aria-label': 'ルートの地図'});
  const line = el('ol', {class: 'legs'}), said = el('p', {class: 'muted', 'aria-live': 'polite'}), from = el('select', {'aria-label': '区間の始まり'}), to = el('select', {'aria-label': '区間の終わり'}), other = el('div', {class: 'routes'});
  const names = el('datalist', {id: 'fixes-' + id}), word = el('input', {type: 'text', list: 'fixes-' + id, autocomplete: 'off', autocapitalize: 'characters', placeholder: '例 HIKNE　または 37.95, 139.11, 新潟', maxlength: '60'});
  const undo = el('button', {type: 'button', class: 'button plain', onclick: () => { chosen = history.pop(); offers = []; said.textContent = '1つ前のルートに戻しました。'; show(); }}, '1つ戻す');
  const editor = el('details', {class: 'editor', ontoggle: () => { map.classList.toggle('editing', editor.open); paint(); }}, el('summary', {}, 'ルートの一部を変える'),
    el('div', {class: 'stack'}, said,
      el('div', {}, el('b', {class: 'label'}, '区間を選んで、別の経路にする'), el('div', {class: 'span'}, from, el('span', {}, 'から'), to, el('button', {type: 'button', class: 'button', onclick: section}, '別の経路を探す')), other),
      el('div', {}, el('label', {}, '地点を加える（地図の点を押しても加えられます）', word), names, el('button', {type: 'button', class: 'button add', onclick: typed}, '加える')),
      el('div', {}, el('b', {class: 'label'}, '通る地点'), line), undo));
  const zoom = step => el('button', {type: 'button', class: 'button plain', 'aria-label': step > 0 ? '地図を拡大' : '地図を縮小', onclick: () => { view.z = Math.max(ZOOMS[0], Math.min(ZOOMS[1], view.z + step)); paint(); }}, step > 0 ? '＋' : '−');
  const frame = el('div', {class: 'frame', hidden: true}, map, el('div', {class: 'zoom'}, zoom(1), zoom(-1)), el('p', {class: 'credit'}, '背景：国土地理院 淡色地図'));
  const source = el('p', {class: 'notice', hidden: true});
  editor.hidden = true;
  root.append(source, message, frame, list, editor);
  word.onkeydown = event => { if (event.key === 'Enter') { event.preventDefault(); typed(); } };

  const ends = () => [place('departure'), place('arrival')];
  const planned = () => { try { const p = plan(); return Math.round((Date.parse(p.eta) - Date.parse(p.etd)) / 60000) || null; } catch { return null; } };
  const whole = points => { const [a, b] = ends(); return [a, ...points, b]; };
  const airway = (a, b, wish) => {  // the airway open from a to the neighbouring b, the wished one first
    const all = network.segments.filter(([p, q, , , oneWay]) => p === a.name && q === b.name || !oneWay && p === b.name && q === a.name).map(s => s[2]);
    return all.includes(wish) ? wish : all[0] || '';
  };

  function fit() {
    const all = [...found, chosen].filter(Boolean).flatMap(r => whole(r.waypoints)), lats = all.map(p => p.lat), lons = all.map(p => p.lon);
    const {width, height} = map.getBoundingClientRect();
    const [south, north, west, east] = [Math.min(...lats), Math.max(...lats), Math.min(...lons), Math.max(...lons)];
    let z = ZOOMS[1];
    while (z > ZOOMS[0] && (xOf(east, z) - xOf(west, z) > width - 70 || yOf(south, z) - yOf(north, z) > height - 70)) z--;
    view = {z, x: (xOf(west, z) + xOf(east, z)) / 2 / 2 ** z, y: (yOf(south, z) + yOf(north, z)) / 2 / 2 ** z};  // the centre at zoom 0
  }

  const project = (p, w, h) => [xOf(p.lon, view.z) - view.x * 2 ** view.z + w / 2, yOf(p.lat, view.z) - view.y * 2 ** view.z + h / 2];

  function nearby() {  // points of the airways close enough to the chosen route to be useful
    const route = whole(chosen.waypoints), marks = [];
    for (let i = 1; i < route.length; i++) for (let n = 0, steps = Math.ceil(km(route[i - 1], route[i]) / 60); n <= steps; n++) {
      const f = n / (steps || 1);
      marks.push({lat: route[i - 1].lat + (route[i].lat - route[i - 1].lat) * f, lon: route[i - 1].lon + (route[i].lon - route[i - 1].lon) * f});
    }
    return Object.entries(network.points).map(([name, [lat, lon]]) => ({name, lat, lon})).filter(p => marks.some(m => Math.abs(m.lat - p.lat) < 1.5 && km(m, p) < NEAR_KM));
  }

  function paint() {
    if (!chosen || !view || frame.hidden) return;
    const {width: w, height: h} = map.getBoundingClientRect(), z = view.z, ox = view.x * 2 ** z - w / 2, oy = view.y * 2 ** z - h / 2;
    map.setAttribute('viewBox', `0 0 ${w} ${h}`);
    const at = p => project(p, w, h), path = points => whole(points).map(p => at(p).map(v => v.toFixed(1)).join()).join(' ');
    const out = [], tag = (p, text, big) => { const [x, y] = at(p); return draw('text', {x, y: y - 9, class: big ? 'name big' : 'name'}, text); };
    for (let ty = Math.max(Math.floor(oy / 256), Math.floor(yOf(JAPAN[2], z) / 256)); ty <= Math.min((oy + h) / 256, yOf(JAPAN[0], z) / 256); ty++) {
      for (let tx = Math.max(Math.floor(ox / 256), Math.floor(xOf(JAPAN[1], z) / 256)); tx <= Math.min((ox + w) / 256, xOf(JAPAN[3], z) / 256); tx++) out.push(draw('image', {href: `/api/tile/${z}/${tx}/${ty}`, x: tx * 256 - ox, y: ty * 256 - oy, width: 256.5, height: 256.5}));
    }
    for (const area of areas) out.push(draw('polygon', {points: area.coords.map(([lat, lon]) => at({lat, lon}).join()).join(' '), class: 'area'}));
    const others = found.filter(r => !same(r.waypoints, chosen.waypoints));
    if (editor.open) {
      const shown = nearby(), known = new Set(shown.map(p => p.name)), spot = name => at({lat: network.points[name][0], lon: network.points[name][1]});
      const drawn = new Set();
      for (const [a, b] of network.segments) {
        if (!known.has(a) || !known.has(b) || drawn.has(a + b)) continue;
        drawn.add(a + b);
        const [[x1, y1], [x2, y2]] = [spot(a), spot(b)];
        out.push(draw('line', {x1, y1, x2, y2, class: 'airway'}));
      }
      for (const p of shown) { const [cx, cy] = at(p); out.push(draw('circle', {cx, cy, r: z < 7 ? 3 : 4, class: 'fix'})); if (z >= 7) out.push(tag(p, p.name)); }
    } else for (const r of others) out.push(draw('polyline', {points: path(r.waypoints), class: 'other'}));
    out.push(draw('polyline', {points: path(chosen.waypoints), class: 'casing'}), draw('polyline', {points: path(chosen.waypoints), class: 'chosen'}));
    chosen.waypoints.forEach((p, i, all) => {
      const [cx, cy] = at(p), stop = p.hold_min !== undefined, passed = !stop && p.via && all[i + 1]?.via === p.via;
      out.push(draw('circle', {cx, cy, r: stop ? 7 : passed ? 3 : 5, class: 'point'}));
      if (!passed) out.push(tag(p, p.hold_min ? `${p.name} ${p.hold_min}分` : p.name, stop));
    });
    if (!editor.open) for (const r of others) {  // the letter where this route is farthest from the chosen one
      const base = whole(chosen.waypoints), far = p => Math.min(...base.map(q => km(p, q)));
      const points = whole(r.waypoints).flatMap((p, i, all) => i ? [{lat: (p.lat + all[i - 1].lat) / 2, lon: (p.lon + all[i - 1].lon) / 2}, p] : [p]);
      const [x, y] = at(points.reduce((a, b) => far(b) > far(a) ? b : a));
      out.push(draw('circle', {cx: x, cy: y, r: 11, class: 'letter'}), draw('text', {x, y: y + 4.5, class: 'letter'}, LETTERS[found.indexOf(r)]));
    }
    for (const p of ends()) { const [cx, cy] = at(p); out.push(draw('circle', {cx, cy, r: 7, class: 'end'}), tag(p, p.name, true)); }
    map.replaceChildren(...out);
  }

  let held = null;
  map.onpointerdown = event => { if (editor.open) { held = {x: event.clientX, y: event.clientY, at: {...view}, moved: false}; map.setPointerCapture(event.pointerId); } };
  map.onpointermove = event => {
    if (!held) return;
    const dx = event.clientX - held.x, dy = event.clientY - held.y;
    if (!held.moved && Math.hypot(dx, dy) < DRAG) return;
    held.moved = true;
    view = {...held.at, x: held.at.x - dx / 2 ** view.z, y: held.at.y - dy / 2 ** view.z};
    paint();
  };
  map.onpointercancel = () => { held = null; };
  map.onpointerup = event => {
    const tap = held && !held.moved;
    held = null;
    if (!tap) return;
    const box = map.getBoundingClientRect(), distance = p => { const [x, y] = project(p, box.width, box.height); return Math.hypot(x - (event.clientX - box.left), y - (event.clientY - box.top)); };
    const near = nearby().map(p => [distance(p), p]).sort((a, b) => a[0] - b[0])[0];
    if (near && near[0] <= TAP) insert(near[1]);
  };

  // changes to a part of the route

  function change(waypoints, text) {
    history.push(chosen);
    chosen = {waypoints, edited: true};
    offers = [];
    show();
    said.textContent = text;
    judge();
  }

  function insert(p) {
    if (chosen.waypoints.some(q => q.name === p.name && km(p, q) < 1)) { said.textContent = `${p.name}は、もう通っています。`; return; }
    const route = whole(chosen.waypoints), extra = i => km(route[i], p) + km(p, route[i + 1]) - km(route[i], route[i + 1]);
    const i = route.slice(0, -1).reduce((best, _, n) => extra(n) < extra(best) ? n : best, 0), next = route[i + 1], waypoints = [...chosen.waypoints];
    if (i < waypoints.length) waypoints[i] = {...next, via: airway(p, next, next.via)};
    waypoints.splice(i, 0, {...p, via: airway(route[i], p, next.via || '')});
    change(waypoints, `${p.name}を、${route[i].name}と${next.name}の間に加えました。`);
  }

  function typed() {
    const text = word.value.trim(), [lat, lon, ...rest] = text.split(/[,、，]+/).map(s => s.trim()), code = text.normalize('NFKC').toUpperCase(), fix = network.points[code];
    if (!text) return;
    const own = !fix && spots().find(s => [s.name, ...s.aliases].some(n => plain(n) === plain(text)));
    const spot = fix ? {name: code, lat: fix[0], lon: fix[1]} : own ? {name: network.points[own.code] ? own.code : own.name, lat: own.lat, lon: own.lon} : lon !== undefined && position(`${lat}, ${lon}`);
    if (!spot || !(Math.abs(spot.lat) <= 90 && Math.abs(spot.lon) <= 180)) { said.textContent = `「${text}」は、航空路のデータにも登録した呼称にもありません。「緯度, 経度, 名前」でも入れられます。`; return; }
    word.value = '';
    insert({...spot, name: (spot.name || rest.join(' ') || `${spot.lat.toFixed(2)}/${spot.lon.toFixed(2)}`).slice(0, 20)});
  }

  function remove(i) {
    const waypoints = [...chosen.waypoints], [gone] = waypoints.splice(i, 1), before = waypoints[i - 1];
    if (waypoints[i]) waypoints[i] = {...waypoints[i], via: before ? airway(before, waypoints[i], waypoints[i].via) : ''};
    change(waypoints, `${gone.name}を外しました。前後の地点を直線で結びます。`);
  }

  async function section() {
    const now = ++turn;
    other.replaceChildren(el('p', {class: 'working'}, '探しています'));
    try {
      const answer = await api('routes', {...plan(), waypoints: chosen.waypoints, section: [+from.value, +to.value]});
      if (now !== turn) return;
      offers = answer.routes;
      other.replaceChildren(...(offers.length ? offers.map(r => el('button', {type: 'button', class: 'route', onclick: () => change(r.waypoints, '区間の経路を入れ替えました。')},
        el('b', {}, r.direct ? '区間を直線で結ぶ' : r.text), el('span', {}, numbers(r)), flags(r))) : [el('p', {class: 'muted'}, 'ほかの経路は見つかりません。区間を長くしてみてください。')]));
    } catch (error) { if (now === turn) other.replaceChildren(failure(error)); }
  }

  function judge() {
    const now = ++turn, route = chosen;
    return waiting = api('routes', {...plan(), waypoints: route.waypoints, evaluate: true}).then(answer => {
      Object.assign(route, answer.routes[0]);
      if (now === turn) show();
    }).catch(error => { if (now === turn) message.replaceChildren(failure(error)); });
  }

  // screen

  function card(r, title) {
    return el('label', {class: 'route'}, el('input', {type: 'radio', name: id, checked: same(r.waypoints, chosen.waypoints), onchange: () => { chosen = r; history = []; offers = []; said.textContent = ''; show(); }}),
      el('b', {}, title), r.text && el('span', {class: 'text'}, r.text), r.distance_nm !== undefined ? el('span', {}, numbers(r)) : el('span', {class: 'working'}, '計算しています'), r.distance_nm !== undefined && flags(r, planned()));
  }

  function show() {
    const best = found.find(r => !r.direct), several = found.filter(r => !r.direct).length > 1, first = best?.minutes != null ? '最適' : '最短';
    list.replaceChildren(...found.map((r, i) => card(r, `${LETTERS[i]}　${r.direct ? '直線（航空路を使わない）' : r === best && several ? `航空路　候補の中で${first}` : '航空路'}`)), ...(found.some(r => same(r.waypoints, chosen.waypoints)) ? [] : [card(chosen, '変更したルート')]));
    const route = whole(chosen.waypoints), option = (p, i, value) => el('option', {value: String(i), selected: i === value}, p.name);
    from.replaceChildren(...route.slice(0, -1).map((p, i) => option(p, i, 0)));
    to.replaceChildren(...route.slice(1).map((p, i) => option(p, i + 1, route.length - 1)));
    from.onchange = () => { if (+to.value <= +from.value) to.value = String(+from.value + 1); };
    to.onchange = () => { if (+to.value <= +from.value) from.value = String(+to.value - 1); };
    if (!offers.length) other.replaceChildren();
    line.replaceChildren(...chosen.waypoints.map((p, i) => el('li', {}, el('span', {class: 'via'}, p.via || '直線'), el('b', {}, p.name), p.hold_min !== undefined ? el('span', {class: 'muted'}, '経由地') : el('button', {type: 'button', 'aria-label': `${p.name}を外す`, onclick: () => remove(i)}, '外す'))));
    if (!chosen.waypoints.length) line.replaceChildren(el('li', {class: 'muted'}, '経由地点はありません。'));
    undo.hidden = !history.length;
    frame.hidden = editor.hidden = false;
    if (!view) fit();
    paint();
  }

  async function search() {
    let body, fresh;
    const now = ++turn;
    try { body = plan(); fresh = JSON.stringify([body.aircraft, body.departure, body.arrival, body.waypoints.map(({hold_min, ...p}) => p)]); } catch (error) {
      found = []; chosen = view = null; key = ''; frame.hidden = editor.hidden = true; list.replaceChildren();
      message.replaceChildren(el('p', {class: 'muted'}, error.message));
      return;
    }
    const moved = fresh !== key;
    if (moved) { found = []; areas = []; chosen = view = null; history = []; offers = []; key = fresh; said.textContent = ''; list.replaceChildren(); frame.hidden = editor.hidden = true; }
    else if (chosen) {  // only the time at a place may differ, so a changed route is kept
      const stays = body.waypoints.map(p => p.hold_min), renewed = r => { let n = 0; return {...r, waypoints: r.waypoints.map(p => p.hold_min === undefined ? p : {...p, hold_min: stays[n++]})}; };
      chosen = renewed(chosen);
      history = history.map(renewed);
    }
    message.replaceChildren(el('p', {class: 'working'}, 'ルート候補を探しています'));
    try {
      network ||= await api('airways');
      if (!names.children.length) names.append(...spots().map(s => el('option', {value: s.name})), ...Object.keys(network.points).map(value => el('option', {value})));
      const answer = await api('routes', body);
      if (now !== turn) return;
      const {current, from: start, until} = answer.data, day = text => text.replace(/-0?/g, '/');
      source.hidden = false;
      source.className = current ? 'muted' : 'notice';
      source.textContent = `${current ? `航空路は、${day(start)}から有効なAIPのデータです（次の版は${day(until)}から）。` : `航空路は、${day(until)}より前のAIPのデータです。この飛行の日には、変わっている可能性があります。`}SID・STAR、閉鎖、NOTAMによる変更は入っていません。飛行計画には、必ず最新のAIPとNOTAMを使ってください。`;
      const before = chosen?.waypoints;
      found = answer.routes;
      areas = answer.areas;
      const kept = before && found.find(r => same(r.waypoints, before));
      const flying = body.aircraft === 'helicopter' ? found.find(r => r.direct) : found[0];  // helicopters mostly fly by sight, off the airways
      chosen = kept || (before ? chosen : flying || found[0]);
      message.replaceChildren(...answer.notes.map(text => el('p', {class: 'muted'}, text)),
        ...(found[0]?.minutes != null ? [el('p', {class: 'muted'}, `SIGMETにかからないもの、所要時間の短いものの順です。時間は真対気速度${answer.tas_kt}ktと予想の風での目安で、上昇・降下は入れていません。`)] : []));
      show();
      if (before && !kept) await judge();
    } catch (error) { if (now === turn) { key = ''; message.replaceChildren(failure(error)); } }
  }

  new ResizeObserver(() => paint()).observe(map);
  let timer;
  return {
    changed() { clearTimeout(timer); waiting = new Promise(done => { timer = setTimeout(() => search().finally(done), 500); }); },
    async waypoints() { await waiting; return chosen?.waypoints || []; },
  };
}
