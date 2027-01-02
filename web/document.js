import {$, el, api, about, cost, forecast, usageRows, web, link, clock, level, failure, header, icao, outside, passage, sound} from './common.js';
import {rate, rated} from './rate.js';
import {tafBox} from './taf.js';
import {packer} from './paper.js';
import {GUIDES, face, onDuty, signed} from './guides.js';

header('/');
const id = new URLSearchParams(location.search).get('id') || '', base = `/api/documents/${id}/`;
const page = $('#page'), viewer = $('#viewer');
const LEVELS = {warning: '警戒', caution: '注意', unknown: '不明', info: '参考'}, PLACED = {departure: '出発', arrival: '到着', alternate: '代替'}, ROLES = {...PLACED, return_departure: '復路出発', return_arrival: '復路到着'};
for (let i = 1; i <= 5; i++) { ROLES[`stop${i}`] = `経由${i}`; ROLES[`return_stop${i}`] = `復路経由${i}`; }
const LETTERS = 'ABCDEF', OFFERS = 3;  // as on the map: the way back goes on with D
const POSITIONS = {before: '予定時刻の前', at_time: '予定時刻にかかる', after: '予定時刻の後'};
let tafs = {}, doc, facts, charts, passages, ai, step, usage, dollar, planFilm, guide, stations = {};

const cat = value => el('span', {class: 'cat ' + (value || '')}, value || '区分不明');
// Documents made before VMC and IMC were judged keep the American categories they were written with.
const observed = metar => metar.decoded.category || metar.decoded.fltCat;
const american = () => doc.facts.some(f => f.decoded?.fltCat || /VFR|IFR/.test(f.worst_at_time?.category));
const day = t => new Date(t * 1000).toLocaleString('ja-JP', {timeZone: 'Asia/Tokyo', day: 'numeric', hour: '2-digit', minute: '2-digit'});
const text = value => (value || '').split(/\n+/).filter(Boolean).map(t => el('p', {}, t));

function zoom(chart) {
  $('img', viewer).src = base + chart.file;
  $('img', viewer).alt = chart.name;
  $('.bar p', viewer).textContent = `${chart.name}　${shown(chart)}`;
  $('.view', viewer).classList.remove('large');
  $('[data-size]', viewer).textContent = '拡大';
  viewer.showModal();
}
$('[data-close]', viewer).onclick = () => viewer.close();
$('[data-size]', viewer).onclick = event => { event.target.textContent = $('.view', viewer).classList.toggle('large') ? '全体' : '拡大'; };

const shown = c => c.valid_jst ? `対象 ${c.valid_jst}` : c.issued_jst ? `${c.by_file ? '気象庁の更新' : '発表'} ${c.issued_jst}` : '';
const gap = c => c.gap_hours === null || c.gap_hours === undefined || Math.abs(c.gap_hours) < 1 ? '' : `（飛行の時刻より${Math.abs(c.gap_hours)}時間${c.gap_hours < 0 ? '前' : '後'}）`;

// The label of a source id, and what a tap on it opens. An id that is not in the data gives nothing.
function cite(ref, extra = {}) {
  const chart = extra.charts?.find(c => c.id === ref && c.available) || (charts.get(ref)?.available && charts.get(ref));
  if (chart) return el('button', {type: 'button', class: 'cite', onclick: () => zoom(chart)}, '図 ' + chart.name);
  const p = extra.docs?.find(d => d.id === ref) || passages.get(ref);
  if (p) {
    const name = `資料 ${p.title}${p.page ? ` p.${p.page}` : ''}`;
    return web(p.url) ? el('a', {class: 'cite', href: p.url, target: '_blank', rel: 'noopener', title: p.heading}, name) : el('span', {class: 'cite', title: p.text}, name);
  }
  const f = facts.get(ref);
  if (f) return el('a', {class: 'cite', href: '#' + anchor(f)}, `${f.type}${f.station || f.number ? ' ' + (f.station || f.number) : ''}`);
  const other = /^(metar|taf|judge):([A-Z]{4})$/.exec(ref);
  return other && other[2] in stations ? el('span', {class: 'cite'}, `${{metar: 'METAR', taf: 'TAF', judge: 'TAF判定'}[other[1]]} ${other[2]}`) : null;
}
const miles = km => Math.round(km / 1.852);
const anchor = f => /^(point|model):/.test(f.id) ? 'airport-' + doc.airports[f.role].icao : f.station ? 'airport-' + f.station : f.id === 'pressure' || f.id === 'sky' ? f.id : /^(upper|sigmet|aireport|detour|cruise)/.test(f.id) ? 'route' : /^(pattern|ground|hazard)/.test(f.id) ? 'study' : f.type === 'NOTAM' ? 'notam' : 'confirm';
const cites = refs => { const found = [...new Set(refs)].map(r => cite(r)).filter(Boolean); return found.length ? el('div', {class: 'cites'}, found) : null; };

function point(p, i) {
  const notes = [['いつ', p.when], ['飛行への影響', p.impact], ['見直すもの', p.check]].filter(([, v]) => v);
  return el('article', {class: 'point'}, el('span', {class: 'level ' + p.level}, LEVELS[p.level]), el('h3', {}, p.title), text(p.analysis),
    notes.length > 0 && el('dl', {}, notes.map(([k, v]) => [el('dt', {}, k), el('dd', {}, v)])), cites([...p.charts, ...p.facts, ...p.docs]), judge('point-' + i));
}
// Only finished explanations are rated: the first ones are replaced when the AI is done.
const judge = target => step === 'done' && rate(id, target);

function timeline(j) {
  const span = j.bars_to - j.bars_from, at = t => Math.max(0, Math.min(100, (t - j.bars_from) / span * 100));
  const groups = (facts.get('taf:' + j.station)?.groups || []).filter(g => !['BASE', 'BECMG', 'FM'].includes(g.kind) && g.to);
  return el('div', {class: 'line', role: 'img', 'aria-label': `TAFの時間変化。${j.bars.map(b => `${day(b.from)}から${b.category || '区分不明'}`).join('、')}`},
    el('div', {class: 'track'}, j.bars.map(b => el('span', {class: (b.category || '') + '-b', style: `flex:${b.to - b.from} 0 0`, title: `${day(b.from)}〜${day(b.to)} ${b.text}`}, b.category || '不明'))),
    groups.length > 0 && el('div', {class: 'temp'}, groups.map(g => el('span', {style: `left:${at(g.from)}%;width:${at(g.to) - at(g.from)}%`, title: `${g.kind} ${day(g.from)}〜${day(g.to)}`}, g.kind))),
    el('div', {class: 'at', style: `left:${at(j.at)}%`}, el('b', {style: at(j.at) < 12 ? 'transform:translate(-4px,20px)' : at(j.at) > 88 ? 'transform:translate(-96%,20px)' : null}, '予定')),
    el('div', {class: 'ends'}, el('span', {}, day(j.bars_from)), el('span', {}, day(j.bars_to))));
}

// The TAF as it was issued, one line a group, with the groups that hold at the judged time marked. A TAF that does not match its decoded groups stays unmarked.
function original(t, j) {
  const lines = t.raw.trim().replace(/\s+(PROB\d\d(?:\s+TEMPO)?|BECMG|TEMPO|FM\d{6})\b/g, '\n$1').split('\n'), groups = t.groups, at = j.at;
  const starts = (line, g) => { const m = /(?:^|\s)(?:FM)?(\d\d)(\d\d)(?:\/\d{4}|\d\d)\b/.exec(line), d = new Date(g.from * 1000 - (m?.[2] === '24' ? 864e5 : 0)); return m && +m[1] === d.getUTCDate() && +m[2] % 24 === d.getUTCHours(); };
  const known = groups.length === lines.length && groups.every((g, i) => i === 0 || starts(lines[i], g)), afresh = groups.findLastIndex(g => g.kind === 'FM' && g.from <= at);
  const holds = (g, i) => ['BASE', 'BECMG', 'FM'].includes(g.kind) ? i >= afresh && g.from <= at && (g.kind === 'BECMG' ? g.settled > at ? '変化中' : '変化済み' : '基本') : g.from <= at && at < g.to && '一時的';
  const utc = new Date(at * 1000).toISOString();
  return el('div', {class: 'original'}, el('p', {class: 'muted'}, `TAFの原文${known ? `（印が、予定時刻 ${day(at)}＝${utc.slice(8, 10)}${utc.slice(11, 13)}${utc.slice(14, 16)}Zに当たる部分）` : ''}`),
    el('div', {class: 'raw'}, lines.map((line, i) => { const now = known && holds(groups[i], i); return el('div', {class: now ? 'on' : null}, line, now && el('small', {}, now)); })));
}

// Reports of the closest aerodrome, for a place that has none of its own.
function nearby(a, role) {
  const near = a.near || {}, worst = facts.get(`judge:${role}-near`), out = [];
  if (near.metar) { const m = facts.get('metar:' + near.metar.icao); out.push(el('p', {}, el('b', {}, `${near.metar.name} ${near.metar.icao}（約${near.metar.km}km）の実況　`), cat(observed(m)), ` ${m.time_jst.slice(6, 11)}`), el('p', {class: 'raw'}, m.raw)); }
  if (near.taf) { const t = facts.get('taf:' + near.taf.icao); out.push(el('p', {}, el('b', {}, `${near.taf.name} ${near.taf.icao}（約${near.taf.km}km）の予報　`), worst.available ? ['予定時刻の最低 ', cat(worst.worst_at_time.category), ` 視程${worst.worst_at_time.visibility} シーリング${worst.worst_at_time.ceiling}`] : worst.note), t.source && el('p', {class: 'notice'}, `手で入力したTAFです（${t.typed}に入力）。CAVOKが取得したものではありません。`), worst.available ? original(t, worst) : el('p', {class: 'raw'}, t.raw)); }
  return out.length > 0 && el('div', {class: 'stack', style: 'margin-top:12px'}, el('p', {class: 'muted'}, `この場所の${near.metar && near.taf ? '電文' : near.taf ? '予報' : '実況'}がないため、最寄りの空港の電文を参考に出しています。距離や地形の違いで、天気は変わります。`), out);
}

// The weather at a point with no aerodrome nearby, item by item: the AI's reading of the charts, then what the code read and the model says.
function reading(f) {
  const said = doc.result.places?.find(p => p.role === f.role);
  const from = l => charts.get(l.chart)?.available ? el('button', {type: 'button', class: 'cite', onclick: () => zoom(charts.get(l.chart))}, l.source) : el('b', {}, l.source);
  const line = l => el('li', {}, from(l), '　', l.text, l.gap_hours && Math.abs(l.gap_hours) >= 1 ? `（滞空の${Math.abs(l.gap_hours)}時間${l.gap_hours < 0 ? '前' : '後'}の図）` : '');
  return [said && text(said.overview), el('h4', {}, '気象図から読んだ滞空中の天気'),
    el('dl', {class: 'reading'}, f.items.map(({item, title, lines}) => [el('dt', {}, title), el('dd', {}, said && [text(said[item].text), cites(said[item].charts)],
      lines.length ? el('ul', {}, lines.map(line)) : !said && el('p', {class: 'muted'}, '今ある図からは読み取れません。'))])),
    el('p', {class: 'muted'}, f.note)];
}

// A point where the flight stays has no reports of its own, only those of an aerodrome nearby.
function over(role) {
  const a = doc.airports[role], said = doc.result.airports.find(x => x.role === role), read = facts.get('point:' + role.replaceAll('_', '-'));
  return el('article', {class: 'airport', id: 'airport-' + a.icao}, el('h3', {}, `${ROLES[role]}　${a.name}　${clock(a.at)}〜${clock(a.until).split(' ')[1]}の上空`), said && [text(said.explanation), judge('airport-' + role)],
    nearby(a, role), read ? reading(read) : a.near?.taf ? null : el('p', {class: 'muted'}, '100km以内の空港に、実況も予報もありません。気象図と「経路と上空」で確かめてください。'));
}

// A TAF for an aerodrome without one. The document itself stays as it was made; the news then offers a new one.
function typing(code) {
  const box = el('div', {class: 'stack'}), put = () => box.replaceChildren(tafBox(code, tafs[code], async found => {
    tafs = found;
    put();
    if (!tafs[code].typed) box.append(el('p', {class: 'muted', role: 'status'}, '入力を消しました。この資料は変わりません。'));
    $('#news').replaceChildren(fresh(await api(`documents/${id}/news`)));
    if (tafs[code].typed) $('#news').scrollIntoView({block: 'center'});
  }));
  put();
  return el('details', {class: 'no-print'}, el('summary', {}, tafs[code].typed ? '入力したTAFを直す' : 'TAFを入力する'), box);
}

function airport(role) {
  if (doc.airports[role].kind === 'point') return over(role);
  const a = doc.airports[role], first = Object.keys(doc.airports).find(r => doc.airports[r].icao === a.icao) === role, metar = facts.get('metar:' + a.icao), tafFact = facts.get('taf:' + a.icao), j = facts.get('judge:' + role), climate = facts.get('climate:' + role);
  const said = doc.result.airports.find(x => x.role === role), when = a.at || (role === 'departure' ? doc.request.etd : doc.request.eta);
  const worst = w => `視程${w.visibility} シーリング${w.ceiling}${w.weather.length ? ' ' + w.weather.join(' ') : ''}`;
  const cell = (name, value) => el('div', {}, el('span', {}, name), el('div', {}, value));
  const changes = j.available ? [...j.permanent_changes.map(c => [{...c, category: c.condition.category}, c.trend]), ...j.temporary_changes.map(c => [c, POSITIONS[c.position]])] : [];
  return el('article', {class: 'airport', id: first ? 'airport-' + a.icao : null},
    el('h3', {}, `${ROLES[role]}　${a.name} ${icao(a.icao)}　${clock(when)}${a.until ? `〜${clock(a.until).split(' ')[1]}` : ''}`),
    el('div', {class: 'now'},
      cell(metar.available ? `実況 ${metar.time_jst.slice(6, 11)}` : '実況', metar.available ? cat(observed(metar)) : 'なし'),
      cell('予定時刻の予報', j.available ? j.at_time.map(s => [cat(s.category), ' ']) : 'なし'),
      cell('予定時刻の最低', j.available ? [cat(j.worst_at_time.category), el('br'), worst(j.worst_at_time)] : 'なし')),
    tafFact.source && el('p', {class: 'notice'}, `手で入力したTAFです（${tafFact.typed}に入力）。CAVOKが取得したものではありません。発表元の原文と見比べてください。`),
    said && [text(said.explanation), judge('airport-' + role)],
    j.available ? [timeline(j), original(tafFact, j)] : el('p', {class: 'muted'}, j.note),
    nearby(a, role),
    changes.length > 0 && el('ul', {class: 'changes'}, changes.map(([c, note]) => el('li', {}, el('b', {}, c.kind + ' ', el('br'), c.period), el('div', {}, cat(c.category), ` ${c.text}`, note && el('span', {class: 'muted'}, `　${note}`))))),
    j.available && j.limits.map(l => el('p', {class: 'muted'}, l)),
    first && tafs[a.icao] && !tafs[a.icao].collected && typing(a.icao),
    climate && el('p', {class: 'muted'}, link(climate.url, climate.title), `　${climate.note}`),
    el('details', {}, el('summary', {}, j.available ? '実況の原文' : '電文の原文'), el('div', {class: 'stack'}, [metar, !j.available && tafFact].filter(Boolean).map(f => el('p', {class: 'raw'}, f.raw || f.note)))));
}

const NS = 'http://www.w3.org/2000/svg';
function draw(tag, props, content) {
  const node = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(props)) node.setAttribute(k, v);
  if (content !== undefined) node.textContent = content;
  return node;
}

// Height against distance along the route: wind and temperature at each model level, shear layers and the 0 °C line.
function section(u, altitude, ends, word = '計画高度') {
  const W = Math.max(960, 170 + 88 * u.points.length), H = 470, left = 74, right = 16, top = 34, bottom = 40, max = 42000, points = u.points;
  const x = i => left + 40 + (W - left - right - 80) * i / (points.length - 1), y = ft => H - bottom - (H - top - bottom) * Math.min(ft, max) / max;
  const svg = draw('svg', {viewBox: `0 0 ${W} ${H}`, class: 'upper', style: `min-width:${Math.round(W * 0.71)}px`, role: 'img', 'aria-label': '経路に沿った上空の風と気温', 'font-size': 12, 'font-family': 'inherit'});
  const add = (...a) => svg.append(draw(...a)), half = (x(1) - x(0)) / 2;
  for (const ft of [10000, 20000, 30000, 40000]) { add('line', {x1: left, x2: W - right, y1: y(ft), y2: y(ft), stroke: '#d3dde2'}); add('text', {x: left - 8, y: y(ft) + 4, 'text-anchor': 'end', fill: '#4c626d'}, level(ft)); }
  const halo = {stroke: '#fff', 'stroke-width': 3, 'paint-order': 'stroke'};
  points.forEach((p, i) => p.layers.filter(l => l.shear_kt >= 12 && l.base_ft < max).forEach(l => {
    const strong = l.shear_kt >= 17;
    add('rect', {x: x(i) - half + 1, width: half * 2 - 2, y: y(l.top_ft), height: y(l.base_ft) - y(l.top_ft), fill: strong ? '#f6c9c4' : '#fbe6bd'});
    add('text', {x: x(i) + half - 5, y: (y(l.top_ft) + y(l.base_ft)) / 2 + 9, 'text-anchor': 'end', 'font-size': 10.5, fill: strong ? '#a8201a' : '#7a4b00'}, `シアー${l.shear_kt}`);
  }));
  const zero = points.map((p, i) => p.freezing_ft === null ? null : `${x(i)},${y(p.freezing_ft)}`).filter(Boolean);
  if (zero.length > 1) { add('polyline', {points: zero.join(' '), fill: 'none', stroke: '#1f5fbf', 'stroke-width': 2, 'stroke-dasharray': '7 4'}); add('text', {x: left + 4, y: +zero[0].split(',')[1] - 5, fill: '#1f5fbf', 'font-weight': 700}, '0℃'); }
  if (altitude) { const at = y(altitude); add('line', {x1: left, x2: W - right, y1: at, y2: at, stroke: '#ffb000', 'stroke-width': 4}); add('text', {x: W - right, y: at - 6, 'text-anchor': 'end', 'font-weight': 700, fill: '#7a4b00'}, `${word} ${level(altitude)}`); }
  points.forEach((p, i) => {
    let last = Infinity;
    p.levels.filter(l => l.ft < max && y(l.ft) <= last - 27 && (last = y(l.ft))).forEach(l => {
      const g = draw('g', {transform: `translate(${x(i) - 26},${y(l.ft)}) rotate(${l.wind_dir + 180})`});
      g.append(draw('path', {d: 'M0 7V-8M-4 -3L0 -8L4 -3', fill: 'none', stroke: '#12262f', 'stroke-width': 1.6}));
      svg.append(g);
      add('text', {x: x(i) - 14, y: y(l.ft) + 1, fill: '#12262f', 'font-weight': 600, ...halo}, `${Math.round(l.wind_kt)}kt`);
      add('text', {x: x(i) - 14, y: y(l.ft) + 13, fill: '#4c626d', 'font-size': 10.5, ...halo}, `${Math.round(l.temp_c)}℃ ${Math.round(l.rh)}%`);
    });
    add('text', {x: x(i), y: H - 14, 'text-anchor': 'middle', fill: '#4c626d'}, p.time_jst.slice(6, 11));
  });
  add('text', {x: left, y: 20, 'font-weight': 700, fill: '#12262f'}, ends[0]);
  add('text', {x: W - right, y: 20, 'text-anchor': 'end', 'font-weight': 700, fill: '#12262f'}, ends[1]);
  points.forEach((p, i) => {  // the time over one point, between its first and last column
    if (!p.hold || points[i - 1]?.hold === p.hold) return;
    let last = i;
    while (points[last + 1]?.hold === p.hold) last++;
    add('line', {x1: x(i) - 20, x2: x(last) + 20, y1: 27, y2: 27, stroke: '#ffb000', 'stroke-width': 4});
    add('text', {x: (x(i) + x(last)) / 2, y: 20, 'text-anchor': 'middle', 'font-weight': 700, fill: '#7a4b00'}, `${p.hold}の上空`);
  });
  return el('div', {class: 'scroll', tabindex: '0'}, svg);
}

// The plan of this document in the form that starts a new one.
function planned() {
  const q = doc.request, end = role => q.sites?.[q[role]] || q[role];
  const body = {aircraft: q.aircraft, departure: end('departure'), arrival: end('arrival'), etd: q.etd, eta: q.eta, detail: q.detail, waypoints: q.waypoints, altitude_ft: q.altitude_by ? undefined : q.altitude_ft, performance: q.performance, ai};
  if (q.alternate) body.alternate = end('alternate');
  if (q.return) body.return = {...q.return, altitude_ft: q.return.altitude_by ? undefined : q.return.altitude_ft, altitude_by: undefined};  // an altitude CAVOK chose is chosen again
  if (planFilm) body.video = planFilm;
  if (guide) body.guide = guide;
  return body;
}

// Other airways or altitudes, when the forecast on the planned route is bad. Choosing one starts a new document.
function detour(d, back) {
  if (!d) return null;
  const signed = (n, unit) => `${n > 0 ? '＋' : n < 0 ? '−' : '±'}${Math.abs(n)}${unit}`, said = el('div', {});
  async function again(r, button) {
    button.disabled = true;
    const body = planned();
    Object.assign(back ? body.return : body, {waypoints: r.waypoints}, r.altitude_ft && {altitude_ft: r.altitude_ft});
    try { location.href = 'document.html?id=' + (await api('documents', body)).id; } catch (error) { said.replaceChildren(failure(error)); button.disabled = false; }
  }
  return el('div', {class: 'stack', id: back ? 'detour-return' : 'detour'}, el('h3', {}, `${back ? '復路の' : ''}代替の経路`),
    el('p', {}, el('span', {class: 'level ' + (d.plan.sigmets?.length ? 'warning' : 'caution')}, '変更を検討'), `計画の経路は、${d.reasons.join('、')}。`),
    d.routes.some(r => r.kind === 'route') && el('figure', {class: 'chart'}, el('button', {type: 'button', 'aria-label': '経路の地図を大きく見る', onclick: () => zoom({file: doc.route_map.file, name: '計画の経路と代替の経路'})}, el('img', {src: base + doc.route_map.file, alt: '計画の経路と代替の経路の地図'})),
      el('figcaption', {}, el('p', {class: 'muted'}, `${doc.back ? '黄色の実線が往路、水色の実線が復路' : '黄色の実線が計画'}、緑の破線が代替、赤い範囲がSIGMET${doc.navwarns?.length ? '、紫の破線の範囲が航行警報の区域' : ''}です。`), el('p', {class: 'credit'}, doc.route_map.credit))),
    price(planned()), d.routes.map((r, i) => el('article', {class: 'offer'}, el('h4', {}, `${LETTERS[i + (back ? OFFERS : 0)]}　${r.kind === 'route' ? '別の経路' : '同じ経路で高度を変える'}${r.altitude_ft ? '　' + level(r.altitude_ft) : ''}`),
      el('p', {class: 'raw'}, r.text),
      el('p', {}, `${r.distance_nm}NM（計画より${signed(r.extra_nm, 'NM')}）`, r.minutes !== null && `　約${r.minutes}分${r.extra_minutes !== null ? `（${signed(r.extra_minutes, '分')}）` : ''}`),
      el('p', {}, r.remaining.length ? `残る点: ${r.remaining.join('、')}` : '計画の経路にある上の理由は、この候補では予測されていません。'),
      el('button', {type: 'button', class: 'button no-print', onclick: event => again(r, event.target)}, 'この候補で資料を作る'))),
    d.note && el('p', {}, d.note),
    d.routes.length > 0 && el('p', {class: 'muted'}, '比べたのは、SIGMET、計画高度の鉛直シアーと着氷しやすさ、時間と距離だけです。NOTAM、訓練空域、地形、SID・STAR、燃料、管制の制限は見ていません。使う前に、最新のAIPとNOTAM、管制機関で確かめてください。'), said);
}

// The altitude CAVOK chose for a plan without one, and what it was compared with.
const height = way => way.altitude_by ? `巡航高度 ${level(way.altitude_ft)}（未入力のためCAVOKの推奨）` : way.altitude_ft ? level(way.altitude_ft) : '巡航高度 未入力';
function recommended(f) {
  if (!f) return null;
  if (!f.available) return el('div', {id: f.id}, el('h3', {}, f.type), el('p', {class: 'notice'}, f.note));
  const [low, high] = f.band_ft;
  return el('div', {class: 'stack', id: f.id}, el('h3', {}, `${f.type}　${level(f.altitude_ft)}`), low !== high && el('p', {}, `同じくらいの条件の高度帯は、${level(low)}〜${level(high)}です。`), el('ul', {}, f.why.map(w => el('li', {}, w))),
    table(['高度', '燃料', '風', 'シアー', '着氷', 'SIGMET'], f.compared.map(c => [el('b', {}, level(c.altitude_ft), c.altitude_ft === f.altitude_ft && ' 推奨'), `+${c.fuel_percent}%`, `${c.tailwind_kt < 0 ? '−' : '+'}${Math.abs(c.tailwind_kt)}kt`, c.shear_kt, `${c.icing}/${c.points}`, c.sigmets.length ? [...new Set(c.sigmets)].join('・') : 'なし'])), el('p', {class: 'muted'}, '燃料は、比べた中で最も少ない高度との差。風は経路の平均で、+が追い風、−が向かい風。シアーは最大の値（kt/1,000ft）。着氷は、着氷しやすい気温と湿りの地点の数。'), el('p', {class: 'muted'}, f.note));
}

function route() {
  const r = doc.result.route, q = doc.request, ends = ['departure', 'arrival'].map(role => doc.airports[role].name);
  const ways = [{u: facts.get('upper'), altitude: q.altitude_ft, by: q.altitude_by, chosen: facts.get('cruise'), ends, found: doc.detour}, ...(doc.back ? [{u: facts.get('upper-return'), altitude: q.return.altitude_ft, by: q.return.altitude_by, chosen: facts.get('cruise-return'), ends: [...ends].reverse(), found: doc.back.detour, back: true}] : [])];
  const reports = doc.facts.filter(f => f.type === 'SIGMET' || f.type === '航空機からの報告');
  return el('section', {class: 'sheet stack', id: 'route'}, el('h2', {}, '経路と上空'), r && text(r.explanation), r && [cites([...r.charts, ...r.facts, ...r.docs]), judge('route')],
    doc.back && el('figure', {class: 'chart'}, el('button', {type: 'button', 'aria-label': '往路と復路の地図を大きく見る', onclick: () => zoom({file: doc.route_map.file, name: '往路と復路'})}, el('img', {src: base + doc.route_map.file, alt: '往路と復路の地図'})), el('figcaption', {}, el('p', {class: 'muted'}, '黄色が往路、水色が復路です。'), el('p', {class: 'credit'}, doc.route_map.credit))),
    ways.map(({u, altitude, by, chosen, ends, found, back}) => [doc.back && el('h3', {}, `${back ? '復路' : '往路'}　${ends.join(' → ')}`), recommended(chosen), detour(found, back), u.available ? [section(u, altitude, ends, by ? '推奨高度' : '計画高度'), el('p', {class: 'muted'}, `矢印は風の吹いていく向き、数字は風速・気温・湿度です。色の付いた層は、鉛直シアーが12kt/1,000ft以上（赤は17以上）で、乱気流の可能性の目安です。14,000ft未満の高さは標準大気から求めた値で、QNHに合わせた高度計の値とは差があります。${u.note}`)] : el('p', {class: 'muted'}, u.note)]),
    reports.map(f => el('div', {}, el('h3', {}, f.type, f.time_jst ? `　${f.time_jst}` : f.valid ? `　${f.valid}` : ''), f.raw ? el('p', {class: 'raw'}, f.raw) : el('p', {class: 'muted'}, f.note))));
}

const STUDY = [['jet', 'ジェット気流（300hPa）'], ['trough', '気圧の谷・尾根と渦度（500hPa）'], ['thermal', '寒気・暖気と前線帯（500・850hPa）'], ['moisture', '湿りと上昇流（700hPa）'], ['change', '飛行時刻までの変化'],
  ['convection', '大気の安定度と対流雲'], ['turbulence', '乱気流'], ['icing', '着氷'], ['low', '霧・低い雲・低層ウインドシアー'], ['agreement', '実況との答え合わせと確からしさ']];

const table = (heads, rows) => el('div', {class: 'scroll'}, el('table', {}, el('thead', {}, el('tr', {}, heads.map(t => el('th', {scope: 'col'}, t)))), el('tbody', {}, rows.map(row => el('tr', {}, row.map(v => el('td', {}, v)))))));
// Charts that are read together stand side by side, now on the left.
const beside = list => list.length > 0 && el('div', {class: 'charts'}, list.map(({chart: c, title}) => el('figure', {class: 'chart'}, el('button', {type: 'button', onclick: () => zoom(c), 'aria-label': c.name + 'を大きく見る'}, el('img', {src: base + c.file, alt: c.name, loading: 'lazy'})),
  el('figcaption', {}, el('h4', {}, title || c.name), el('p', {class: 'time'}, shown(c), el('em', {}, gap(c))), el('p', {class: 'credit'}, link(c.page, '提供元で見る'), `　${c.credit}`)))));
const picture = (id, title) => charts.get(id)?.available ? [{chart: charts.get(id), title}] : [];
const explained = key => doc.result.study?.[key] && [text(doc.result.study[key].text), cites(doc.result.study[key].charts)];

// The surface charts: centres, fronts, isobars and what changes until the forecast. Documents made before this have none, or the centres only.
function surface() {
  const f = facts.get('pressure');
  if (!f) return null;
  const whole = f.available && f.changes, title = whole ? '地上天気図の解析' : '地上の高気圧・低気圧', time = c => c.time_jst.replace(' JST', '');
  const centres = c => c.systems.length ? table(['種類', '気圧', !c.forecast && '移動', '位置'].filter(Boolean), c.systems.map(s => [el('b', {}, s.kind), s.pressure_hpa ? s.pressure_hpa + 'hPa' : '—', ...(c.forecast ? [] : [s.moving || '—']),
    [s.area, el('br'), el('span', {class: 'muted'}, s.where, s.why && !s.why.startsWith('経路から') && s.why !== '経路のすぐ近く' && [el('br'), s.why])]])) : el('p', {}, c.left_out === undefined ? 'この図に、中心の記載はありません。' : 'この飛行に影響する範囲に、中心はありません。');
  const fronts = c => c.fronts && (c.fronts.length ? table(['前線', '経路との位置', '元の低気圧'], c.fronts.map(x => [el('b', {}, x.kind), x.where, x.low || '—'])) : el('p', {}, '経路から約270NM以内に、前線はありません。'));
  const isobars = c => c.gradient && table(['経路の地点', '気圧', '間隔（4hPaごと）', '低圧側', '上空の風の目安'], [...c.gradient, ...(c.narrowest?.interval_km ? [{...c.narrowest, at: `最も狭い所（${c.narrowest.at}）`}] : [])].map(g =>
    [el('b', {}, g.at), g.pressure_hpa ? g.pressure_hpa + 'hPa' : '—', g.interval_km ? `約${g.interval_km}km` : '広い', g.lower || '—', g.geostrophic_kt ? `${g.wind_from}の風 約${g.geostrophic_kt}kt` : '—']));
  const changes = c => el('div', {}, el('h3', {}, `実況図から予想図（${c.to_jst.replace(' JST', '')}）までの変化`), [['高気圧・低気圧', c.systems], ['前線', c.fronts], ['等圧線の間隔', c.gradient]].map(([name, items]) => el('div', {}, el('h4', {}, name),
    items.length ? el('ul', {}, items.map(i => el('li', {}, i.text))) : el('p', {class: 'muted'}, name === '前線' ? '経路の近くに、前線の変化はありません。' : '経路の近くに、比べられるものはありません。'))));
  return el('section', {class: 'sheet stack', id: 'pressure'}, el('h2', {}, title), !f.available ? el('p', {class: 'notice'}, f.note) : [
    whole && beside([...picture('chart:surface-now', '実況図'), ...picture('chart:surface-forecast', '予想図'), ...picture('chart:surface-forecast-return', '予想図（復路）')]),
    explained('surface'), whole && f.changes.map(changes),
    f.charts.map(c => el('div', {}, el('h3', {}, `${c.forecast ? '予想図' : '実況図'}　${time(c)}`), centres(c), fronts(c), isobars(c))),
    el('p', {class: 'muted'}, (f.charts.some(c => c.left_out) ? '飛行する時刻に、中心が経路から約270NM以内（台風は約430NM以内）にあるか、約540NM以内で、中心を囲む等圧線か低気圧の前線が経路にかかるものだけを出しています。範囲はCAVOKの目安です。' : '') + '経路に近い順です。気圧は中心の値です。気象庁防災情報XML（地上実況図・地上予想図）から作成しました。予想図には、移動の記載がありません。位置は、経路のいちばん近い所から見た方角と距離です。'
      + (whole ? '等圧線の間隔、上空の風の目安、実況図と予想図の中心・前線の対応は、CAVOKの推定です。気象庁の発表ではありません。上空の風の目安は、地面の摩擦が効かない高さの地衡風で、地上の風ではありません。' : ''))]);
}

// What the clouds and the rain mean for the route. Documents made before this have neither the reading nor the text.
function sky() {
  const f = facts.get('sky');
  if (!f && !doc.result.study?.sky) return null;
  const from = s => s.from_nm ?? miles(s.from_km), to = s => s.to_nm ?? miles(s.to_km), beyond = f?.note.includes('30NM') ? '30NM' : '約27NM';
  const away = () => f && doc.request.etd ? Math.round((Date.parse(doc.request.etd) - Date.parse(doc.collected_at)) / 36e5) : 0;
  return el('section', {class: 'sheet stack', id: 'sky'}, el('h2', {}, '雲と降水の飛行ルートへの影響'), beside([...picture('chart:satellite'), ...picture('chart:radar')]), explained('sky'),
    f?.radar.length > 0 && el('div', {}, el('h3', {}, 'レーダーで見た経路の降水'), f.radar.map(r => el('div', {}, el('h4', {}, `${r.when}　${r.time_jst.replace(' JST', '')}`), r.ways.map(w => [w.way && el('p', {}, el('b', {}, w.way)),
      w.sections.length ? table(['区間（出発地から）', '経路との位置', '最大の強さ'], w.sections.map(s => [el('b', {}, to(s) - from(s) < 10 ? `約${from(s).toLocaleString()}NM` : `約${from(s).toLocaleString()}〜${to(s).toLocaleString()}NM`), s.on_route ? '経路にかかる' : beyond + '以内', s.strongest])) : el('p', {}, `経路の${beyond}以内に、降水は写っていません。`)])))),
    away() >= 2 && el('p', {class: 'notice'}, `衛星とレーダーは、出発の約${away()}時間前の状態です。出発の前に、最新の画像で確かめてください。`), f && el('p', {class: 'muted'}, f.note));
}

// What the upper-air charts and the figures say together. Documents made before this have neither.
function study() {
  const s = doc.result.study, close = doc.charts.flatMap(c => (c.near || []).map(near => ({...c, ...near, chart: c}))), ground = facts.get('ground'), upper = facts.get('upper');
  if (!s && !close.length) return null;
  const marks = n => s ? s.marks.filter(m => m.chart === n.id && m.basis) : [], some = n => n === null || n === undefined ? '—' : n;
  const drawn = close.filter(n => n.marked), plain = close.filter(n => !n.marked && !n.lettered), lettered = close.filter(n => n.lettered), hazard = facts.get('hazard');
  const figure = n => el('figure', {class: 'chart'}, el('button', {type: 'button', onclick: () => zoom({...n.chart, file: n.marked || n.file, name: n.name}), 'aria-label': n.name + 'を大きく見る'}, el('img', {src: base + (n.marked || n.file), alt: '', loading: 'lazy'})),
    el('figcaption', {}, el('h4', {}, n.name + (n.chart.id.endsWith('-return') ? '（復路）' : '')), el('p', {class: 'time'}, shown(n.chart), el('em', {}, gap(n.chart))), marks(n).length > 0 && el('ul', {}, marks(n).map(m => el('li', {}, el('b', {}, m.label), `　${m.basis}`))),
      el('p', {class: 'credit'}, link(n.page, '提供元で見る'), n.lettered ? '　気象庁の国内悪天予想図から地図の部分を切り抜き、経路と域の文字を重ねて作成' : '　気象庁ホームページの図を経路の周りで切り抜き、経路・緯線・経線' + (n.marked ? '・解析した線' : '') + 'を重ねて作成')));
  const profile = upper?.available ? upper.points.filter(p => p.showalter !== undefined) : [], lowest = profile.map(p => p.showalter).filter(v => v !== null), highest = profile.map(p => p.k_index).filter(v => v !== null);
  return el('section', {class: 'sheet stack', id: 'study'}, el('h2', {}, '上空と悪天の解析'), s && [text(s.overview), judge('study')],
    drawn.length > 0 && el('div', {}, el('h3', {}, '天気図に重ねた解析'), el('p', {class: 'muted'}, (s ? '実線・色の付いた範囲・丸は、AIが図から読み取った位置です。' : '') + '「計算」とある破線は、数値予報の格子からコードが計算した谷・尾根・ジェット気流の軸・寒気の等温線です。どちらも目安で、気象庁の解析ではありません。赤紫の線が経路です。'), el('div', {class: 'charts'}, drawn.map(figure))),
    s && STUDY.filter(([key]) => s[key]).map(([key, title]) => el('div', {}, el('h3', {}, title), text(s[key].text), cites(s[key].charts))),
    hazard && el('div', {}, el('h3', {}, '国内悪天予想図の域と経路'), el('div', {class: 'charts'}, lettered.map(figure)), el('ul', {}, hazard.texts.map(t => el('li', {}, t))), el('p', {class: 'muted'}, hazard.note)),
    plain.length > 0 && el('details', {}, el('summary', {}, `線を重ねていない拡大図（${plain.length}枚）`), el('div', {class: 'charts'}, plain.map(figure))),
    (ground?.available || lowest.length > 0) && el('details', {}, el('summary', {}, '解析に使った数値'),
      lowest.length > 0 && el('p', {}, `経路の上空　ショワルター安定指数の最低 ${Math.min(...lowest)}（0に近いか負で、対流雲が発達しやすい）　K指数の最高 ${Math.max(...highest)}（大きいほど発達しやすい）`),
      ground?.available && ground.airports.map(a => el('p', {}, el('b', {}, `${ROLES[a.role]} ${a.name}　`), `${a.time_jst}　気温と露点の差 ${a.spread_c}℃　地上の風 ${Math.round(a.wind_kt)}kt　約2,500ftの風 ${some(a.wind_925_kt)}kt　リフティド指数 ${some(a.lifted_index)}　CAPE ${some(a.cape)}J/kg　${a.inversions === null ? '' : a.inversions.length ? `逆転層 ${a.inversions.map(([from, to, warmer]) => `${from.toLocaleString()}〜${to.toLocaleString()}ftで＋${warmer}℃`).join('、')}` : '逆転層は現れていません'}`)),
      el('p', {class: 'muted'}, 'Open-Meteoの数値予報からの計算です。観測値ではなく、高度の間隔が粗いため、薄い層は現れません。')));
}

function notice(n) {
  const outside = n.in_hours === false;  // its schedule does not touch the flight
  return el('div', {class: 'offer'}, el('p', {}, n.level && !outside && el('span', {class: 'level ' + (n.level === 'warning' && n.schedule && !n.in_hours ? 'caution' : n.level)}, n.title), n.period,
    outside && el('span', {class: 'muted'}, `　この飛行の時間帯の外${n.title ? `（${n.title}）` : ''}`)), el('p', {class: 'raw'}, n.raw));
}

function notams() {
  const places = [...Object.keys(ROLES).filter(p => p in PLACED || doc.notams.some(n => n.place === p)), 'route'], name = p => p === 'route' ? '経路と福岡FIR' : `${ROLES[p]}　${doc.airports[p].name}`;
  return el('section', {class: 'sheet stack', id: 'notam'}, el('h2', {}, 'NOTAM'), el('p', {class: facts.get('notam').stale || !facts.get('notam').available ? 'notice' : 'muted'}, facts.get('notam').note),
    places.map(p => [p, doc.notams.filter(n => n.place === p)]).filter(([p, items]) => items.length || facts.get('notam').available && (p === 'route' || icao(doc.airports[p]?.icao))).map(([p, items]) => {
      const marked = items.filter(n => n.level && n.in_hours !== false), rest = items.filter(n => !marked.includes(n));
      return el('details', {open: marked.length > 0}, el('summary', {}, `${name(p)}（${items.length}件${marked.length ? `、うち印のあるもの${marked.length}件` : ''}）`),
        items.length ? marked.map(notice) : el('p', {class: 'muted'}, '入れたファイルにはありません。発表がないことの保証ではありません。'),
        rest.length > 0 && (marked.length ? el('details', {}, el('summary', {}, `印のないもの（${rest.length}件）`), rest.map(notice)) : rest.map(notice)));
    }),
    facts.get('notam').available && el('p', {class: 'muted'}, '原文の時刻は世界時（UTC）、見出しの期間は日本時間です。印は、NOTAMの符号（Qコード）から付けました。時間帯（D項）が、出発地では出発、到着地では到着の前後1時間、ほかでは飛行の前後1時間までにかからないものは、印を外しています。読み取れない時間帯は、かかるものとして扱います。'),
    el('p', {class: 'credit'}, '国土交通省航空局のデジタルノータム（SWIM）を、CAVOKが飛行に合わせて選びました。国が作成した資料ではありません。'));
}

function navwarns() {
  const status = facts.get('navwarn'), items = doc.navwarns;
  return el('section', {class: 'sheet stack', id: 'navwarn'}, el('h2', {}, '航行警報'), el('p', {class: status.stale || !status.available ? 'notice' : 'muted'}, status.note),
    items.some(w => w.areas.length) && el('figure', {class: 'chart'}, el('button', {type: 'button', 'aria-label': '航行警報の区域の地図を大きく見る', onclick: () => zoom({file: doc.route_map.file, name: '経路と航行警報の区域'})}, el('img', {src: base + doc.route_map.file, alt: '経路と航行警報の区域の地図', loading: 'lazy'})),
      el('figcaption', {}, el('p', {class: 'muted'}, '紫の破線の範囲が、下の航行警報の区域です。'), el('p', {class: 'credit'}, doc.route_map.credit))),
    items.map(w => el('div', {class: 'offer', id: w.id.replace(':', '-')}, el('p', {}, el('span', {class: 'level ' + w.level}, w.what), w.place),
      w.uses.map(u => el('p', {}, u.period, '　', u.lies)),
      w.notams && el('p', {class: 'muted'}, w.notams.length ? `区域と期間が重なるNOTAM: ${w.notams.join('・')}` : '区域と期間が重なるNOTAMは、取り込んだファイルには見当たりません。航空局の情報で確かめてください。'),
      el('p', {class: 'raw'}, w.raw), w.also.length > 0 && el('p', {class: 'muted'}, `同じ内容: ${w.also.join('・')}`))),
    status.available && el('p', {class: 'muted'}, '見出しの期間は日本時間です。原文の時刻は、Zの付くものが世界時（UTC）、付かないものが日本時間です。射撃・ロケット・落下物などの空に及ぶ種類と火山は全ての高度で、捜索救難・クレーン・無人機・気球などは2,000ft以下の飛行と滞空する地点で選びます。経路が区域の10NM以内を通る時刻の前後1時間に、期間がかかるものです。扇形の区域など、形を読み替えることがあります。船のための情報なので、空域の制限は分かりません。'),
    el('p', {class: 'credit'}, 'このサービスは、海しるAPIを利用して取得した情報をもとに作成しているが、サービスの内容は海上保安庁によって保証されたものではない。'));
}

function chart(c) {
  const read = doc.result.charts.find(x => x.id === c.id);
  return el('figure', {class: 'chart', id: c.id.replace(':', '-')},
    c.available && el('button', {type: 'button', onclick: () => zoom(c), 'aria-label': c.name + 'を大きく見る'}, el('img', {src: base + c.file, alt: '', loading: 'lazy'})),
    el('figcaption', {}, el('h4', {}, c.name), c.available ? el('p', {class: 'time'}, shown(c), el('em', {}, gap(c))) : el('p', {class: 'muted'}, c.note),
      read && [text(read.finding), read.impact && el('p', {}, el('b', {}, 'この飛行では　'), read.impact), judge('chart-' + c.id)],
      read ? el('details', {}, el('summary', {}, '図の読み方'), el('p', {class: 'muted'}, `${c.what}。${c.how}`)) : [el('p', {}, c.what), el('p', {class: 'muted'}, c.how)],
      el('p', {class: 'credit'}, link(c.page, '提供元で見る'), `　${c.credit}`)));
}

// What the AIs used for this document, its video and its questions.
function spent(used) {
  const rows = Object.entries(used || {});
  if (!rows.length) return null;
  const again = rows.filter(([key]) => key.startsWith('briefing_document/')).reduce((sum, [, u]) => sum + u.calls, 0) - 1;
  const total = rows.reduce((sum, [, u]) => ({usd: sum.usd + u.usd, unknown: sum.unknown + u.unknown}), {usd: 0, unknown: 0});
  return el('details', {class: 'spent'}, el('summary', {}, `かかった費用　${cost(total, dollar)}`), again >= 0 && el('p', {}, again ? `指摘を受けた書き直し: ${again}回` : '指摘を受けた書き直し: なし'), usageRows(used, dollar),
    el('p', {class: 'muted'}, `トークンは各社が返した数、金額は公表の単価から計算したものです（1ドル${dollar}円）。請求の額とは少し違うことがあります。`, el('a', {href: '/usage'}, '月ごとの費用を見る')));
}

function checksNote() {
  const last = doc.checks.at(-1), by = doc.result.by;
  if (!by) return null;
  return el('div', {class: 'stack'}, el('p', {class: 'muted'}, `解析・解説は${by.label}（${by.model}）が作りました。`, !last ? '別のAIによる事実確認はしていません。' : last.ok ? `${last.label}（${last.model}）が、データと図に合うことを確認しました。AIの確認は完全ではありません。` : `${last.label}（${last.model}）が、次の点に疑問を残しています。`),
    last && !last.ok && el('ul', {class: 'error summary'}, last.issues.map(i => el('li', {}, `${i.where}: ${i.problem}`))), valuesNote(by.values),
    by.cases && el('p', {class: 'muted'}, `似た天気の訂正事例${by.cases}件を、注意としてAIに渡しました。`));
}

// What the program found when it compared the figures of the text with the data.
function valuesNote(values) {
  if (!values) return null;
  const {cut, added, unsure} = values, list = (title, items) => items.length > 0 && el('details', {}, el('summary', {}, `${title} ${items.length}件`), el('ul', {class: 'summary'}, items.map(t => el('li', {}, t))));
  return el('div', {}, el('p', {class: 'muted'}, '文章の中の空港・高気圧や低気圧・飛行時刻などの値は、プログラムがデータと照合しました。図だけから読める値は照合できません。'),
    list('データと合わないため除いた文', cut.map(i => `${i.where}: 「${i.sentence}」 ${i.problem}`)), list('書き漏れていたため、データから加えた文', added.map(i => `${i.what}: ${i.text}`)),
    list('数値のデータにない値（図の読み取りなど。原図で確認）', unsure.map(i => `${i.where}: 「${i.sentence}」 ${i.problem.split('。')[0]}`)));
}

// Areas on a chart can only be confirmed by a person. Who looked, and when, stays with the document.
function originals(items) {
  const box = el('div', {class: 'stack', id: 'originals'});
  if (!items?.length) return box;
  box.replaceChildren(el('h3', {}, `原図で確認　${items.filter(i => i.done).length}/${items.length}`), el('p', {class: 'muted'}, 'AIは、図の中の範囲や高度を読み間違えることがあり、プログラムでは見つけられません。原図を見た人が印を付けてください。'),
    ...items.map(item => {
      const tick = el('input', {type: 'checkbox', checked: Boolean(item.done), onchange: async () => {
        tick.disabled = true;
        try { box.replaceWith(originals((await api(`documents/${id}/originals`, {key: item.key, done: tick.checked})).originals)); } catch (error) { tick.checked = !tick.checked; tick.disabled = false; tick.closest('div').append(failure(error)); }
      }});
      return el('div', {}, el('label', {}, tick, ' ', el('b', {}, item.title), `　${item.look}`), item.charts.map(c => charts.get(c)?.available && cite(c)), item.done && el('p', {class: 'muted'}, `${item.done.by} が ${clock(item.done.at)} に確認`));
    }));
  return box;
}

// For administrators, on a practice document: an AI of a company looks for errors, and a person decides about each of them.
function reviewBox(status) {
  const box = el('div', {class: 'no-print stack', id: 'review'});
  if (!status.practice || step !== 'done' || !doc.result.by) return box;
  let others = [], problem = false;
  const judge = async (n, verdict) => { const fresh = await api(`practice/${id}/${n}`, {verdict}); show(fresh.review); };
  const objection = (x, n) => {
    const said = el('div', {'aria-live': 'polite'}), button = (name, run) => el('button', {type: 'button', class: 'button plain', onclick: async () => { try { await run(); } catch (error) { said.replaceChildren(failure(error)); } }}, name);
    return el('li', {class: 'told'}, x.verdict && el('p', {}, el('span', {class: 'level ' + (x.verdict === 'right' ? 'info' : 'unknown')}, x.verdict === 'right' ? '正しい指摘' : '誤った指摘'), el('span', {class: 'muted'}, `${x.by}　${clock(x.judged_at)}`)),
      el('p', {class: 'words'}, el('b', {}, '指された文　'), x.quote, !x.quoted && el('span', {class: 'muted'}, '（この文は、資料にそのままの形ではありません）')), el('p', {class: 'words'}, el('b', {}, '問題　'), x.problem),
      el('p', {class: 'words'}, el('b', {}, '正しい読み方の案　'), x.right), el('p', {class: 'words'}, el('b', {}, '根拠　'), x.basis),
      el('div', {class: 'row'}, x.verdict !== 'right' && button('正しい指摘', () => judge(n, 'right')), x.verdict !== 'wrong' && button('誤った指摘', () => judge(n, 'wrong')), x.verdict && button('判定を取り消す', () => judge(n, null)),
        x.verdict === 'right' && !problem && el('a', {class: 'button plain', href: `/feedback?practice=${id}&n=${n}`}, '訂正事例を書く')), x.verdict === 'right' && problem && el('p', {class: 'muted'}, '問題集の資料なので、訂正事例にはできません。答えを見て解くことになるためです。'), said);
  };
  const show = r => {
    const busy = r?.step === 'running', said = el('div', {'aria-live': 'polite'});
    const ask = o => el('button', {type: 'button', class: 'button plain', onclick: async event => {
      if (r?.issues?.some(x => x.verdict) && !confirm('もう一度頼むと、前の指摘と判定は消えます。書いた訂正事例は残ります。')) return;
      event.target.disabled = true;
      try { show((await api(`practice/${id}/review`, {provider: o.name})).review); } catch (error) { said.replaceChildren(failure(error)); event.target.disabled = false; }
    }}, `${o.label}に頼む`);
    box.replaceChildren(el('div', {class: 'stack'}, el('h3', {}, '外部の生成AIの指摘（管理者）'),
      el('p', {class: 'muted'}, 'この練習用の資料の図・データ・文章を、選んだAIの会社へ送り、誤りを指摘させます。費用は、頼む人のキーにかかります。指摘は間違っていることも、見逃しもあります。原図とデータで確かめてから判定してください。'),
      r?.step === 'failed' && failure(r.error),
      busy ? el('p', {class: 'working', role: 'status'}, `${r.label}が調べています（数分かかります）`) : others.length ? el('div', {class: 'row'}, others.map(ask)) : el('p', {class: 'notice'}, '頼める外部の生成AIがありません。設定画面で「使う生成AIの切り替え」を「資料ごとに選ぶ」にし、APIキーを入れてください。'), said,
      r?.step === 'done' && [el('p', {}, `${r.label}（${r.model}）の指摘 ${r.issues.length}件　${clock(r.at)}`), r.issues.length > 0 && el('ul', {class: 'stack'}, r.issues.map(objection))]));
    if (busy) setTimeout(async () => { const now = await api('documents/' + id).catch(() => null); show(now ? now.review : r); }, 4000);
  };
  api('practice').then(data => { others = data.reviewers; problem = data.documents.find(d => d.id === id)?.problem; show(status.review); }, () => {});
  return box;
}

// For administrators: several models check this document with known errors in it.
function trialBox(trial) {
  const box = el('div', {class: 'no-print', id: 'trial'});
  if (step !== 'done' || !doc.result.by || !doc.result.study) return box;
  const show = t => {
    const start = el('button', {type: 'button', class: 'button plain', onclick: async () => {
      start.disabled = true;
      try { show((await api(`documents/${id}/trial`, {})).trial); } catch (error) { start.after(failure(error)); start.disabled = false; }
    }}, t?.step === 'done' ? 'もう一度比べる' : ai.writer === 'inhouse' ? '比べる' : '比べる（約60円）');
    box.replaceChildren(el('details', {open: Boolean(t)}, el('summary', {}, '確認のAIを比べる（管理者）'),
      el('p', {class: 'muted'}, 'この資料の写しに、時刻・風速・図の印などの誤りをわざと入れ、使えるAI（Gemini、GPT-6.1 Sol、GPT-6.1 Terra、部内の生成AI）が見つけられるかを比べます。元の資料は変わりません。GeminiとChatGPTの費用は、比べる人のキーにかかります。部内の生成AIで作った資料は、部内のモデルだけで比べます。'),
      t?.step === 'failed' && failure(t.error),
      t?.step === 'running' ? el('p', {class: 'working', role: 'status'}, '比べています（数分かかります）') : start,
      t?.step === 'done' && [
        el('ul', {class: 'stack'}, t.models.map(m => el('li', {}, el('b', {}, m.model), `　見つけた誤り ${m.found.filter(Boolean).length}/${t.planted.length}　ほかの指摘 ${m.other}件　${m.seconds}秒　${m.usd === null ? '' : cost({usd: m.usd, unknown: 0}, dollar)}`))),
        el('h4', {}, '入れた誤り'), el('ul', {class: 'stack'}, t.planted.map((p, i) => el('li', {}, `${p.kind}（${charts.get(p.where.replace(/^図 /, ''))?.name || ROLES[p.where] || p.where}）: ${p.right} → ${p.wrong}`, el('div', {class: 'muted'}, t.models.map(m => `${m.model.replace('gpt-6.1-', '')}: ${m.found[i] ? '発見' : '見逃し'}`).join('　'))))),
        t.models.map(m => el('details', {}, el('summary', {}, `${m.model} の指摘 ${m.issues.length}件`), el('ul', {}, m.issues.map(x => el('li', {}, `${x.where}: ${x.problem}`))))),
        el('p', {class: 'muted'}, '発見か見逃しかは、指摘の文に誤りの値や印の番号があるかで機械的に判定しています。指摘の全文も確かめてください。')]));
    if (t?.step === 'running') setTimeout(async () => { const now = await api('documents/' + id).catch(() => null); show(now ? now.trial : t); }, 4000);
  };
  api('me').then(({user}) => user?.role === 'admin' && show(trial), () => {});
  return box;
}

function film(video) {
  const box = el('div', {class: 'stack', id: 'video'}), pick = name => el('select', {'aria-label': name, style: 'width:auto;margin:0'}), said = el('p', {class: 'muted'}), length = pick('長さ');
  const make = el('button', {class: 'button', onclick: async () => {
    make.disabled = true;
    try { await api(`documents/${id}/video`, {length: length.value || 'standard'}); watch(); } catch (error) { box.append(failure(error)); make.disabled = false; }
  }}, video?.step === 'done' ? '動画を作り直す' : 'ブリーフィング動画を作る');
  if (video && !['done', 'failed'].includes(video.step)) {
    box.append(el('p', {class: 'working', role: 'status'}, `動画: ${video.label}${video.progress ? `（${video.progress[0]}/${video.progress[1]}）` : ''}`));
    return box;
  }
  if (video?.step === 'failed') box.append(failure(video.error));
  if (video?.step === 'done') {
    const player = el('video', {controls: true, playsInline: true, preload: 'metadata', src: `${base}video.mp4?${encodeURIComponent(video.created_at)}`}), list = video.chapters || [];
    const time = s => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
    box.append(player);
    if (video.voice_by) box.append(el('p', {class: 'credit'}, video.voice_by));
    if (video.note) box.append(el('p', {class: 'muted'}, video.note));
    if (list.length) box.append(el('ol', {class: 'chapters'}, list.map(c => el('li', {}, el('button', {type: 'button', onclick: () => { player.currentTime = c.start + 0.05; player.play(); }}, el('span', {}, time(c.start)), c.title)))),
      el('details', {}, el('summary', {}, '読み原稿を見る'), list.map(c => [el('h4', {}, c.title), el('p', {}, c.text)]), el('p', {class: 'muted'}, `原稿: ${video.script_by}`)));
  }
  const fee = el('div', {}), ask = () => fee.replaceChildren(price({...planned(), video: {length: length.value || 'standard'}}, e => e.video ? `動画の費用の目安: ${about(e.video)}` : '動画の費用の目安は、単価の分からないモデルのため出せません。'));
  length.onchange = ask;
  box.append(said, fee, el('div', {class: 'row'}, length, make, video?.step === 'done' && el('a', {class: 'button plain', href: base + 'video.mp4', download: `cavok-${id}.mp4`}, '保存')));
  api('options').then(o => { length.replaceChildren(...Object.entries(o.length.choices).map(([k, label]) => el('option', {value: k, selected: k === (video?.length || o.length.default)}, label))); said.textContent = sound(o, GUIDES[guide]?.name, o.mode === 'inhouse' || ai.writer === 'inhouse'); ask(); });
  return box;
}

// The first tap asks, the second one deletes.
function remover() {
  const button = el('button', {class: 'button plain', onclick: async () => {
    if (!button.dataset.sure) { button.dataset.sure = 'yes'; button.textContent = '本当に消す（元に戻せません）'; return; }
    try { await api(`documents/${id}/delete`, {}); location.href = '/'; } catch (error) { button.after(failure(error)); }
  }}, 'この資料を消す');
  return button;
}

async function watch() {
  const status = await api('documents/' + id).catch(() => null);
  if (status) $('#video').replaceWith(film(status.video));
  if (!status || !['done', 'failed'].includes(status.video?.step)) setTimeout(watch, 3000);
}

// ---- questions to the AI guides ----
function answered(entry) {
  return el('article', {}, el('p', {class: 'q'}, entry.question), el('div', {class: 'a'}, signed(entry.who), changes(entry.changes), shots(entry.charts), prose(entry.answer, entry), used(entry), entry.error && failure(entry.error), by(entry), entry.answer && rate(id, 'answer-' + entry.at)));
}
const by = e => e.by && el('p', {class: 'credit'}, `${e.by.label}（${e.by.model}）の回答です。別のAIによる確認はしていません。${e.values ? '空港・高気圧や低気圧・飛行時刻などの値は、プログラムがデータと照合しました。' : ''}${e.values?.cut.length ? `データと合わない文を${e.values.cut.length}つ除きました。` : ''}${clock(e.at)}`);
const changes = list => list?.length > 0 && el('div', {class: 'level caution', style: 'display:block;padding:8px 12px;font-weight:500'}, el('b', {}, '資料を作ったあとに新しい発表がありました'), list.map(c => el('p', {class: 'raw'}, c.raw)));
const shots = list => list?.some(c => c.available) && el('div', {class: 'shots'}, list.filter(c => c.available).map(c => el('button', {type: 'button', onclick: () => zoom(c)}, el('img', {src: base + c.file, alt: ''}), el('span', {}, el('b', {}, c.name), el('br'), shown(c)))));
const used = entry => entry.docs?.length > 0 && el('details', {}, el('summary', {}, `調べた参考資料 ${entry.docs.length}件`), entry.docs.map(passage));
const prose = (value, extra) => value.split(/\n\s*\n/).map(part => el('p', {}, part.split(/(\[[a-z]+:[A-Za-z0-9-]+(?:\]|$)|\[(?:upper|detour|cruise)(?:-return)?\])/).map(bit => /^\[[a-z]+(-return)?(:|\])/.test(bit) ? cite(bit.replace(/[[\]]/g, ''), extra) : bit)));

function ask(chat) {
  const talk = el('div', {class: 'talk', 'aria-live': 'polite'}), input = el('textarea', {'aria-label': '質問', rows: '1', maxLength: 500, placeholder: '質問を入れる'}), send = el('button', {class: 'button main'}, '聞く');
  // A weather chart explains weather: not a NOTAM, not a navigational warning, and not data that is missing.
  const refs = p => { const held = p.attention_ids.flatMap(i => doc.attention[i]?.refs || []); return held.length ? held : p.facts; };
  const first = doc.result.points.find(p => p.level !== 'unknown' && !/NOTAM|航行警報/.test(p.title) && !refs(p).some(r => /^(notam|navwarn)(:|$)/.test(r)));
  const hints = [first && `「${first.title}」とある理由を、天気図で説明して`, `${doc.airports.arrival.name}の天気は、到着が1時間遅れるとどう変わる？`, `${doc.request.altitude_by ? '推奨高度' : doc.request.altitude_ft ? '計画高度' : '経路'}で揺れや着氷に注意する区間は？`].filter(Boolean);
  const panel = el('aside', {class: 'ask', 'aria-label': 'AIへの質問'}, el('header', {}, face(guide), el('h2', {}, GUIDES[guide].name + 'に質問する'), el('button', {type: 'button', class: 'button plain close-ask', onclick: () => panel.classList.remove('open')}, '閉じる')), talk,
    el('form', {onsubmit: event => { event.preventDefault(); if (input.value.trim() && !send.disabled) question(input.value.trim()); }}, el('div', {class: 'row'}, input, send)));
  const intro = el('div', {class: 'stack'}, el('p', {}, '気象図と参考資料を開きながら、この資料への質問に答えます。'), el('div', {class: 'hints'}, hints.map(h => el('button', {type: 'button', onclick: () => question(h)}, h))));
  talk.append(...(chat.length ? chat.map(answered) : [intro]));
  // 229: Safari ends the conversion of Japanese before the Enter that confirms it, which must not send the question
  input.addEventListener('keydown', event => { if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); panel.lastElementChild.requestSubmit(); } });

  async function question(q) {
    intro.remove();
    send.disabled = true;
    const entry = {question: q, answer: '', charts: [], docs: [], who: guide};
    const step = el('p', {class: 'working'}, '質問を送っています'), seen = el('div'), pictures = el('div'), words = el('div', {class: 'a'}), rest = el('div');
    const box = el('article', {}, el('p', {class: 'q'}, q), el('div', {class: 'a'}, signed(entry.who), seen, pictures, words, step, rest));
    talk.append(box);
    box.scrollIntoView({block: 'start', behavior: 'smooth'});
    const events = {
      step: e => { step.textContent = e.text; },
      changes: e => seen.append(changes(e.changes)),
      charts: e => { entry.charts = e.charts; pictures.append(shots(e.charts) || ''); },
      docs: e => { entry.docs = e.docs; },
      text: e => { entry.answer += e.text; words.replaceChildren(...prose(entry.answer, entry)); },
      error: e => rest.append(failure(e.text)),
      done: e => box.replaceWith(answered(e.entry)),
    };
    try {
      const response = await fetch(base + 'ask', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({question: q})});
      if (!response.ok) throw Error((await response.json()).error);
      input.value = '';
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let rest = '', finished = false;
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        const lines = (rest + value).split('\n');
        rest = lines.pop();
        for (const line of lines) { const e = JSON.parse(line); finished = finished || e.type === 'done'; events[e.type]?.(e); }
      }
      if (!finished) throw Error('通信が途中で切れました。回答はサーバーで続いています。少し待ってから画面を開き直してください。');
    } catch (error) { rest.append(failure(error)); }
    step.remove();
    send.disabled = false;
  }
  return panel;
}

// ---- newer weather ----
// What a new document or a video would cost, filled in when the answer comes.
function price(body, show = e => forecast(e, Boolean(body.video))) {
  const box = el('p', {class: 'muted'});
  api('estimate', body).then(e => box.replaceChildren(show(e)), () => {});
  return box;
}

const open = did => { location.href = 'document.html?id=' + did; };
function renew(plan, words) {
  const said = el('div', {}), button = el('button', {type: 'button', class: 'button', onclick: async () => {
    button.disabled = true;
    try { open(plan ? (await api(`plans/${plan}/now`, {})).plan.building : (await api('documents', planned())).id); } catch (error) { said.replaceChildren(failure(error)); button.disabled = false; }
  }}, words);
  return [button, price(planned()), said];
}

function fresh(news) {
  if (news.over) return el('p', {class: 'muted'}, '到着予定を過ぎた飛行です。新しい発表は確かめていません。');
  const at = clock(news.at).split(' ')[1], missed = news.missed.length > 0 && el('p', {class: 'muted'}, `${news.missed.join('と')}の一部は、提供元につながらず確かめられていません。`);
  const other = news.newer ? el('p', {}, el('a', {class: 'button main', href: 'document.html?id=' + news.newer}, 'この飛行の新しい資料を開く')) : news.building ? el('p', {}, el('a', {class: 'button', href: 'document.html?id=' + news.building}, '作り直している資料を開く')) : null;
  if (!news.changes.length) return el('div', {class: 'stack'}, el('p', {class: 'muted'}, news.missed.length ? `${at}に確かめた範囲では、資料より新しい発表は見つかっていません。` : `${at}に確かめました。資料より新しい電文と気象図はありません（衛星とレーダーを除く）。`), missed, other);
  return el('div', {class: 'notice stack'}, el('p', {}, el('b', {}, `資料を作ったあとに、新しい発表が${news.changes.length}件あります`), `（${at}確認）`),
    el('details', {open: news.changes.length < 4}, el('summary', {}, '新しい発表を見る'), el('ul', {class: 'stack'}, news.changes.map(c => el('li', {}, el('b', {}, c.name), c.issued_jst && `　${c.issued_jst}発表`, c.raw && el('p', {class: 'raw'}, c.raw), c.note && el('p', {class: 'muted'}, c.note))))),
    missed, other || renew(news.plan, '最新の資料で作り直す'));
}

async function follow() {
  if (doc.practice) return $('#news').replaceChildren();  // nobody flies it, and it is not to be made again as a real one
  if (document.hidden) { document.addEventListener('visibilitychange', follow, {once: true}); return; }
  try {
    const news = await api(`documents/${id}/news`);
    $('#news').replaceChildren(fresh(news));
    if (!news.over) setTimeout(follow, 180000);
  } catch (error) { $('#news').replaceChildren(failure(error)); setTimeout(follow, 180000); }
}

// The explanations come a few minutes after the data. A reader who has moved on is not thrown back to the top.
async function wait() {
  const status = await api('documents/' + id).catch(() => null), box = $('#news');
  if (status?.step === 'done') {
    if (scrollY < 200 && !$('.ask.open') && !$('.ask textarea')?.value && !$('.talk article')) return location.reload();
    return box.replaceChildren(el('div', {class: 'notice stack'}, el('p', {}, '解析と解説ができました。'), el('button', {type: 'button', class: 'button main', onclick: () => location.reload()}, '解説を加えて表示する')));
  }
  if (status?.step === 'failed') return box.replaceChildren(failure(status.error));
  if (status) $('.working', box)?.replaceChildren(status.label);
  setTimeout(wait, status?.cheap === 'waiting' ? 30000 : 3000);
}

function render(status) {
  doc = status.document;
  ai = status.ai;
  step = status.step;
  usage = status.usage;
  dollar = status.yen;
  planFilm = status.film;
  guide = status.guide;
  facts = new Map(doc.facts.map(f => [f.id, f]));
  charts = new Map(doc.charts.map(c => [c.id, c]));
  passages = new Map(doc.library.map(p => [p.id, p]));
  const r = doc.request, covered = new Set(doc.result.points.flatMap(p => p.attention_ids)), left = doc.attention.filter((_, i) => !covered.has(i)), panel = ask(status.chat);
  document.title = `${doc.airports.departure.name}→${doc.airports.arrival.name} ${clock(r.etd)} | CAVOK`;
  const nav = [['points', '注意点'], ...(facts.has('pressure') ? [['pressure', facts.get('pressure').changes ? '地上天気図の解析' : '高気圧・低気圧']] : []), ...(facts.has('sky') || doc.result.study?.sky ? [['sky', '雲と降水']] : []), ['airports', '空港'], ...(doc.result.study || doc.charts.some(c => c.near?.length) ? [['study', '上空と悪天の解析']] : []), ['route', '経路と上空'], ['charts', '気象図'], ['library', '参考資料'], ...(doc.notams ? [['notam', 'NOTAM']] : []), ...(doc.navwarns ? [['navwarn', '航行警報']] : []), ['confirm', '確認すること']];
  page.className = 'plan';
  page.replaceChildren(el('div', {class: 'stack'},
    el('header', {class: 'flight'}, el('h1', {}, doc.airports.departure.name, el('small', {}, icao(r.departure)), doc.back ? ' ⇄ ' : ' → ', doc.airports.arrival.name, el('small', {}, icao(r.arrival))),
      el('p', {}, `${doc.back ? '往路　' : ''}${clock(r.etd)} 出発　${clock(r.eta)} 到着　${height(r)}　${doc.distance_nm}NM${doc.airports.alternate ? '　代替 ' + doc.airports.alternate.name : ''}`),
      doc.route_text && r.waypoints.length > 0 && el('p', {class: 'muted'}, 'ルート ' + doc.route_text),
      doc.back && [el('p', {}, `復路　${clock(r.return.etd)} 出発　${clock(r.return.eta)} 到着　${height(r.return)}　${doc.back.distance_nm}NM`), r.return.waypoints.length > 0 && el('p', {class: 'muted'}, '復路のルート ' + doc.back.route_text)],
      el('p', {class: 'muted'}, `データ ${new Date(doc.collected_at).toLocaleString('ja-JP', {timeZone: 'Asia/Tokyo', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'})}（日本時間）`), outside(), onDuty(guide),
      el('div', {id: 'news', class: 'no-print', 'aria-live': 'polite'}, status.step === 'failed' ? failure(status.error) : status.step !== 'done' ? el('div', {class: 'notice'}, el('p', {}, el('b', {}, '電文・気象図・規則による注意点を先に出しています。')), el('p', {class: 'working'}, status.label), el('p', {}, '解析と解説は、できたら加えます。')) : el('p', {class: 'working'}, '新しい発表を確かめています'))),
    status.practice && el('div', {class: 'notice'}, el('p', {}, el('b', {}, '練習用の資料です。'), '飛行はプログラムが作った架空のもので、NOTAMや航行警報などは入っていません。実際の飛行には使えません。')),
    el('nav', {class: 'jump', 'aria-label': '資料の中'}, nav.map(([to, name]) => el('a', {href: '#' + to}, name))),
    el('section', {class: 'sheet stack', id: 'points'}, el('p', {class: 'headline'}, doc.result.headline), doc.result.by && el('ul', {class: 'summary'}, doc.result.summary.map(s => el('li', {}, s))),
      doc.notices.map(n => el('p', {class: 'muted'}, n)), el('div', {}, doc.result.points.map((p, i) => point(p, i))),
      left.length > 0 && el('div', {}, el('h3', {}, 'データがない・判定できない・そのほかの点'), left.map(p => el('p', {class: 'muted', style: 'margin-top:8px'}, el('span', {class: 'level ' + p.level}, LEVELS[p.level]), `${p.place} ${p.title}。${p.detail}`))), checksNote(), status.step === 'done' && originals(status.originals), reviewBox(status), trialBox(status.trial), spent(usage)),
    status.step === 'done' && el('section', {class: 'sheet stack no-print', id: 'feedback'}, el('h2', {}, 'この資料の評価'), el('p', {class: 'muted'}, '資料全体の評価です。注意点・空港・経路・図・質問への回答は、それぞれの下で評価できます。評価とコメントは管理者が読みます。'), judge('overall')),
    status.step === 'done' && el('section', {class: 'sheet stack no-print'}, el('h2', {}, '動画・保存・印刷・削除'), outside(), film(status.video), packer(id, page),
      el('div', {class: 'row'}, el('button', {class: 'button plain', onclick: () => print()}, '印刷・PDFで保存'), remover())),
    surface(),
    sky(),
    el('section', {class: 'sheet', id: 'airports'}, el('h2', {style: 'margin-bottom:14px'}, '空港の実況と予報'), Object.keys(doc.airports).map(airport), el('p', {class: 'muted', style: 'margin-top:16px'}, american() ? 'この資料は、VMC・IMCの表示に直す前に作ったものです。VFR・MVFR・IFR・LIFRは米国FAAの区分で、日本のVMC・IMCの判定ではありません。'
      : 'VMC・IMCは、航空法施行規則第5条の離着陸の条件（地上視程5,000m以上、雲高300m以上）に当てはめた目安です。飛行中の視程と雲からの距離や、空港ごとの最低気象条件は判定していません。')),
    study(),
    route(),
    doc.spots?.length > 0 && el('section', {class: 'sheet', id: 'spots'}, el('h2', {}, '近くの地点の呼称'), el('p', {class: 'muted'}, '管理者が登録した呼称のうち、出発地・到着地・経路から約11NM以内の地点です。'),
      el('ul', {}, doc.spots.map(s => el('li', {class: 'source'}, el('b', {}, s.name), s.reading && `（${s.reading}）`, el('span', {class: 'muted'}, `　${[s.code, `${s.lat}, ${s.lon}`, s.aliases.length && '別の呼び方 ' + s.aliases.join('、')].filter(Boolean).join('　')}`), s.note && el('p', {class: 'muted'}, s.note))))),
    el('section', {class: 'sheet', id: 'charts'}, el('h2', {}, '気象図'), Object.entries(doc.groups).map(([key, name]) => { const items = doc.charts.filter(c => c.group === key); return items.length > 0 && el('div', {style: 'margin-top:18px'}, el('h3', {}, name), el('div', {class: 'charts'}, items.map(chart))); })),
    el('section', {class: 'sheet', id: 'library'}, el('h2', {}, '参考資料'), el('p', {class: 'muted'}, '今回の現象に関わる部分です。題名を押すと本文が開きます。文中の事例は、今回の天気ではありません。'), Object.entries(doc.library.reduce((m, p) => ({...m, [p.topic]: [...(m[p.topic] || []), p]}), {})).map(([topic, items]) => el('div', {style: 'margin-top:14px'}, el('h3', {}, topic), items.map(passage)))),
    // The weather to its end, then the notices, then what to confirm: the order of the video as well.
    doc.notams && notams(),
    doc.navwarns && navwarns(),
    el('section', {class: 'sheet stack', id: 'confirm'}, el('h2', {}, '出発までに確認すること'), ['notam', 'navwarn'].filter(k => facts.has(k)).map(k => el('p', {}, el('b', {}, facts.get(k).type + '　'), facts.get(k).note)),
      el('p', {}, 'この資料は意思決定を助ける参考情報です。運航の判断は、気象庁と航空局の正式な情報で行ってください。'),
      el('p', {class: 'credit'}, '電文: 気象庁ほか（NOAA/NWS Aviation Weather Center経由）。上空の予報: Open-Meteo。気象図・解説: 気象庁ホームページの公共データを加工して作成。'))),
    panel);
  document.body.append(el('button', {class: 'button main open-ask no-print', onclick: () => { panel.classList.add('open'); }}, face(guide), GUIDES[guide].name + 'に質問する'));
}

// What is folded on the screen is open on paper, and folded again afterwards.
let unfolded = [];
addEventListener('beforeprint', () => {
  unfolded = [...page.querySelectorAll('details:not([open])')].filter(d => !d.closest('.no-print') && !d.matches('.spent'));
  unfolded.forEach(d => { d.open = true; });
  page.querySelectorAll('img[loading]').forEach(img => { img.loading = 'eager'; });
});
addEventListener('afterprint', () => { unfolded.forEach(d => { d.open = false; }); unfolded = []; });

async function load() {
  try {
    const status = await api('documents/' + id);
    if (status.document) {
      [{places: stations}] = await Promise.all([api('stations'), rated(id)]);
      const {request, step, owner} = status, coming = Date.parse((request.return || request).eta) > Date.now();
      // What a person types counts only in that person's own documents; one without an owner is the first administrator's.
      if (step === 'done' && coming && (await api('me')).user?.id === (owner || 1)) tafs = await api('tafs').then(t => t.stations, () => ({}));
      render(status);
      if (status.step === 'done') follow(); else if (status.step !== 'failed') wait();
      if (status.video && !['done', 'failed'].includes(status.video.step)) setTimeout(watch, 3000);
      return;
    }
    const r = status.request, title = el('h1', {}, `${r.names?.departure || r.departure} → ${r.names?.arrival || r.arrival}`);
    if (status.step === 'failed') return page.replaceChildren(el('div', {class: 'sheet stack'}, title, failure(status.error), el('a', {class: 'button', href: '/'}, '飛行計画に戻る')));
    page.replaceChildren(el('div', {class: 'sheet stack'}, title, el('p', {class: 'working', role: 'status'}, status.label + (status.progress?.[1] ? `（${status.progress[0]}/${status.progress[1]}）` : '')), el('p', {class: 'muted'}, 'この画面を閉じても、作成は続きます。')));
    setTimeout(load, 2000);
  } catch (error) { page.replaceChildren(failure(error)); }
}
load();
