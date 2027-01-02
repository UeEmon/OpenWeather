import {$, el, api, forecast, clock, level, failure, header, icao, sound} from './common.js';
import {chooser, introductions, staff} from './guides.js';
import {routePlanner} from './routes.js';
import {stopList} from './stops.js';
import {planList} from './plans.js';
import {tafPanel} from './taf.js';
import {basis, confirmed} from './confirm.js';

header('/');
// Which edition this is, and where its AI works. Only this screen says so.
const PLACES = {inhouse: '部内の生成AIを使います', both: '外部と部内の生成AIを選べます', external: '外部の生成AIを使います'};
Promise.all([api('me'), api('ai')]).then(([{edition}, {mode}]) => {
  $('#edition').replaceChildren(el('b', {}, edition.label), PLACES[mode]);
  $('#edition').hidden = false;
}, () => {});
const form = $('#plan'), list = $('#list');
const ROLES = {departure: '出発地', arrival: '到着地', alternate: '代替地'}, SITE = 'site', sites = {};
let known = {kinds: {}, places: {}}, spots = [], timer;

function when(minutes) {  // a wall-clock value for Japan, whatever the phone's own time zone is
  const step = 600000, t = new Date(Math.ceil((Date.now() + minutes * 60000) / step) * step + 9 * 3600000);
  return t.toISOString().slice(0, 16);
}

const flown = r => [
  el('b', {}, ['departure', 'arrival'].map(role => r.names?.[role] || known.places[r[role]]?.name || r[role]).join(r.return ? ' ⇄ ' : ' → ')),
  el('div', {}, `${r.return ? '往路 ' : ''}${clock(r.etd)}〜${clock(r.eta).split(' ')[1]}`, r.altitude_ft && `　${level(r.altitude_ft)}`, r.aircraft === 'helicopter' && '　ヘリコプター'),
  r.return && el('div', {}, `復路 ${clock(r.return.etd)}〜${clock(r.return.eta).split(' ')[1]}`)];

function row(item) {
  const busy = !['done', 'failed'].includes(item.step), count = item.progress?.[1] ? `（${item.progress[0]}/${item.progress[1]}）` : '';
  return el('li', {}, el('a', {href: 'document.html?id=' + item.id}, flown(item.request), item.practice && el('span', {class: 'muted'}, '練習用（架空の飛行）'),
    el('span', {class: 'state ' + (item.step === 'failed' ? 'failed' : busy ? 'busy' : '')}, busy ? item.label + count : item.step === 'failed' ? '失敗' : `${clock(item.created_at)} 作成${item.video?.step === 'done' ? '・動画あり' : ''}`), item.by && el('span', {class: 'muted'}, `　${item.by}`)));
}

const plans = planList($('#plans'), $('#next'), flown);
async function refresh() {
  clearTimeout(timer);
  let soon = false;
  try {
    const {documents} = await api('documents');
    list.replaceChildren(...(documents.length ? documents.map(row) : [el('li', {class: 'muted'}, 'まだありません。飛行計画から作ると、ここに並びます。')]));
    soon = documents.some(d => !['done', 'failed'].includes(d.step));
  } catch (error) { list.replaceChildren(failure(error)); }
  await plans.refresh();
  timer = setTimeout(refresh, soon ? 3000 : 20000);
}

const store = (key, value) => { try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* blocked storage */ } };
const recall = key => { try { return JSON.parse(localStorage.getItem(key)); } catch { return null; } };

// "35.64, 139.84" as map apps copy it, or degrees, minutes and seconds such as N35°38'12" E139°50'30".
function position(text) {
  const plain = text.normalize('NFKC').toUpperCase(), numbers = plain.match(/\d+(?:\.\d+)?/g)?.map(Number) || [];
  if (numbers.length === 2) return {lat: numbers[0], lon: numbers[1]};
  if (numbers.length === 6 || numbers.length === 4) {
    const half = numbers.length / 2, degrees = part => part.reduce((sum, n, i) => sum + n / 60 ** i, 0);
    return {lat: degrees(numbers.slice(0, half)), lon: degrees(numbers.slice(half))};
  }
  return null;
}

function siteBox(role) {
  const name = el('input', {type: 'text', maxlength: '30', placeholder: '例 ○○グラウンド'}), place = el('input', {type: 'text', inputmode: 'text', placeholder: '例 35.6401, 139.8403'});
  const words = el('input', {type: 'text', placeholder: '例 東京都江東区新木場4丁目', maxlength: '100'}), found = el('div', {class: 'found', 'aria-live': 'polite'});
  const fill = s => { name.value = s.name; place.value = `${(+s.lat).toFixed(5)}, ${(+s.lon).toFixed(5)}`; found.replaceChildren(); routes.changed(); };
  const search = async () => {
    if (!words.value.trim()) return;
    found.replaceChildren(el('p', {class: 'working'}, '探しています'));
    try {
      const {places} = await api('place?q=' + encodeURIComponent(words.value.trim()));
      found.replaceChildren(...(places.length ? places.map(p => el('button', {type: 'button', onclick: () => fill(p)}, p.name)) : [el('p', {class: 'muted'}, '見つかりません。緯度と経度を入れてください。')]));
    } catch (error) { found.replaceChildren(failure(error)); }
  };
  words.onkeydown = event => { if (event.key === 'Enter') { event.preventDefault(); search(); } };
  const used = recall('cavok-sites') || [], own = spots.filter(s => !(s.code in known.places));
  const box = el('div', {class: 'site stack', hidden: true}, el('b', {}, ROLES[role] + 'の場外離着陸場'),
    own.length > 0 && el('label', {}, '登録した地点', el('select', {onchange: event => { if (event.target.value) fill(own[+event.target.value]); }}, el('option', {value: ''}, '選んでください'), own.map((s, i) => el('option', {value: String(i)}, s.name)))),
    used.length > 0 && el('label', {}, '前に使った場所', el('select', {onchange: event => { if (event.target.value) fill(used[+event.target.value]); }}, el('option', {value: ''}, '選んでください'), used.map((s, i) => el('option', {value: String(i)}, s.name)))),
    el('label', {}, '住所や地名で探す', words), el('button', {type: 'button', class: 'button', onclick: search}, '探す'), found,
    el('label', {}, '名前（任意）', name), el('label', {}, '緯度, 経度（地図アプリの座標をそのまま貼れます）', place));
  sites[role] = {box, fill, read() {
    const at = position(place.value);
    if (!at) throw Error(`${ROLES[role]}の場外離着陸場は、「緯度, 経度」の形で入れてください。`);
    return {name: name.value.trim(), ...at};
  }};
  return box;
}

const helicopter = () => form.elements.aircraft.value === 'helicopter';
const groups = () => Object.entries(known.kinds).filter(([kind]) => helicopter() || !['public', 'private'].includes(kind))
  .map(([kind, label]) => el('optgroup', {label}, Object.entries(known.places).filter(([, p]) => p.kind === kind).map(([code, p]) => el('option', {value: code}, `${p.name} ${icao(code)}`))));

function choices(role) {
  $('#permit').hidden = !helicopter();
  $('#performance').hidden = helicopter();
  const select = form.elements[role], before = select.value;
  select.replaceChildren(...(role === 'alternate' ? [el('option', {value: ''}, 'なし')] : []), ...(helicopter() ? [el('option', {value: SITE}, '場外離着陸場')] : []),
    ...groups());
  choose(role, before);
}

function choose(role, code) {
  const select = form.elements[role];
  select.value = code;
  if (select.selectedIndex < 0) select.value = {departure: 'RJTT', arrival: 'RJFF', alternate: ''}[role];
  sites[role].box.hidden = select.value !== SITE;
}

const place = role => form.elements[role].value === SITE ? sites[role].read() : form.elements[role].value;
function flight() {
  const f = form.elements, body = {aircraft: f.aircraft.value, departure: place('departure'), arrival: place('arrival'), etd: f.etd.value, eta: f.eta.value, waypoints: stops.read(), ...(!helicopter() && {performance: f.performance.value})};
  return f.altitude.value ? {...body, altitude_ft: Math.round(+f.altitude.value)} : body;
}
function flightBack() {
  const f = form.elements, there = flight(), body = {aircraft: there.aircraft, departure: there.arrival, arrival: there.departure, etd: f.back_etd.value, eta: f.back_eta.value, waypoints: backStops.read()};
  const altitude = f.back_altitude.value;
  return altitude ? {...body, altitude_ft: Math.round(+altitude)} : body;
}
const spot = role => { const p = place(role); return typeof p === 'string' ? known.places[p] : {...p, name: p.name || ROLES[role]}; };
const routes = routePlanner($('#route'), position, flight, spot, 'route', () => spots);
const routesBack = routePlanner($('#back-route'), position, flightBack, role => spot(role === 'departure' ? 'arrival' : 'departure'), 'route-back', () => spots);
// The ends of the flight for the map of the stops; one that is not entered yet is left out.
const ends = () => ['departure', 'arrival'].map(role => { try { return spot(role); } catch { return null; } });
const stops = stopList($('#stops'), position, groups, () => known.places, () => { routes.changed(); tafs.want(wanted()); }, () => spots, ends);
const backStops = stopList($('#back-stops'), position, groups, () => known.places, () => { routesBack.changed(); tafs.want(wanted()); }, () => spots, () => ends().reverse(), false);

const tafs = tafPanel($('#tafs'));
// The aerodromes of the plan; a stop that is not complete yet names none.
function wanted() {
  const landed = list => { try { return list.read().map(p => p.place); } catch { return []; } };
  return [...Object.keys(ROLES).map(role => form.elements[role].value), ...landed(stops), ...(form.elements.round.checked ? landed(backStops) : [])];
}

const wall = (value, minutes) => new Date(Date.parse(value + 'Z') + minutes * 60000).toISOString().slice(0, 16);  // the screen's times are wall-clock times of Japan
function round() {
  const f = form.elements, on = f.round.checked;
  $('#back').hidden = !on;
  f.back_etd.required = f.back_eta.required = on;
  if (!on) return;
  if (!f.back_etd.value && f.eta.value) f.back_etd.value = wall(f.eta.value, 60);
  if (!f.back_eta.value && f.back_etd.value && f.etd.value && f.eta.value) f.back_eta.value = wall(f.back_etd.value, Math.max(10, (Date.parse(f.eta.value + 'Z') - Date.parse(f.etd.value + 'Z')) / 60000));
  routesBack.changed();
}
// The route depends on these fields only; the ones inside the route part and the AI choices must not start a new search.
form.addEventListener('change', event => {
  const {name} = event.target, places = ['aircraft', 'performance', 'departure', 'arrival', 'altitude'].includes(name) || event.target.closest('.site');
  if (name === 'round') round();
  if (places || name === 'round' || name === 'alternate') tafs.want(wanted());
  if (places || ['etd', 'eta'].includes(name)) routes.changed();
  if (form.elements.round.checked && (places || ['back_etd', 'back_eta', 'back_altitude'].includes(name))) routesBack.changed();
});

// The briefing is an hour before the departure until the user sets another time.
let timed = false;
function starting() {
  const f = form.elements, later = f.start.value === 'later';
  $('#later').hidden = !later;
  f.brief_at.required = later;
  $('button.main', form).textContent = later ? '飛行予定に加える' : '今すぐブリーフィング資料を作る';
  if (!timed && f.etd.value) f.brief_at.value = wall(f.etd.value, -60);
}
form.addEventListener('change', event => {
  if (event.target.name === 'brief_at') timed = Boolean(event.target.value);
  if (['start', 'etd', 'brief_at'].includes(event.target.name)) starting();
});

// ---- quality, video and what it will cost ----
const NOTES = {high: 'AIがより長く考えて書き、指摘があれば2回まで直します。', standard: 'これまでと同じ作り方です。',
  inhouse: '部内の生成AIでは、「節約」は「標準」と同じ作り方です。「高め」は、指摘があれば2回まで直します。',
  light: '解説は安いモデル（ClaudeはSonnet）か短い考察で書き、ChatGPTのキーがなくGeminiが使えれば、事実確認をGeminiに替えます。渡す図と数値、書く項目、確認する内容は標準と同じですが、図の読み取りの細かさに差が出ることがあります。'};
let cheaper = [], checkers, picked = false;  // the usual checking AI, and whether the person chose one by hand
let sides = {}, labels = {};  // which AIs belong together: the companies', or the organisation's own
const inside = () => form.elements.side.value === 'inhouse';
function switched() {
  const usual = sides[form.elements.side.value], own = k => k === 'none' || inside() === (k === 'inhouse');
  for (const role of ['writer', 'checker']) {
    form.elements[role].replaceChildren(...choicesOf[role].filter(own).map(c => el('option', {value: c, selected: c === usual[role]}, labels[c])));
  }
  picked = false;
  const trainee = inside() || options.mode === 'inhouse';
  staff($('#guides'), trainee);
  $('#guide-note').hidden = trainee;
  $('#trainee-note').hidden = !trainee;
  $('#side-note').textContent = inside() ? '飛行計画と気象の資料を、外部の生成AIに送りません。確認も動画の音声も部内で行います。' : '飛行計画と気象の資料を、選んだAIの会社に送ります。';
  $('#film .muted')?.replaceChildren(sound(options, undefined, inside()));
}
let choicesOf = {}, options;
function checking() {
  if (inside()) return;
  const f = form.elements, saving = checkers?.of_quality[f.quality.value];
  if (checkers && !picked) f.checker.value = saving && saving !== f.writer.value ? saving : sides.external.checker;
}
const wishes = () => {
  const f = form.elements;
  return {ai: {writer: f.writer.value, checker: f.checker.value, quality: f.quality.value}, ...(f.film.value === 'yes' && {video: {length: f.length_of_film.value}})};
};
let asked = 0, asking;
function estimate() {
  const f = form.elements, box = $('#estimate'), halved = () => f.start.value === 'later' && f.cheap.value === 'yes';
  if (!f.writer) return;  // the choices are still loading
  if ($('#cheap').hidden = !cheaper.includes(f.writer.value)) f.cheap.value = 'no';  // only with the own key of the AI's company
  const cheap = halved();
  $('#film').hidden = f.film.value !== 'yes';
  $('#cheap-note').hidden = f.cheap.value !== 'yes';
  $('#quality-note').textContent = f.writer.value === 'none' ? 'AIを使わないため、質の選択は使いません。' : NOTES[inside() ? 'inhouse' : f.quality.value];
  clearTimeout(asking);
  asking = setTimeout(async () => {
    const turn = ++asked, body = {...wishes(), aircraft: f.aircraft.value, detail: f.detail.checked, ...(f.round.checked && {return: {}})};
    try {
      const e = await api('estimate', body);
      if (turn !== asked) return;
      const none = f.writer.value === 'none', twice = f.start.value === 'later' && !cheap && !none;
      box.replaceChildren(el('p', {}, el('b', {}, forecast(e, Boolean(body.video), cheap))),
        ...basis(e, {none, twice, cheap}));
      box.hidden = false;
    } catch { box.hidden = true; }  // the flight can be planned without it
  }, 250);
}
form.addEventListener('change', event => {
  if (event.target.name === 'side') switched();
  if (event.target.name === 'checker') picked = true;
  if (['quality', 'writer'].includes(event.target.name)) checking();
  estimate();
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  const button = $('button.main', form), f = form.elements;
  $('#message').replaceChildren();
  button.disabled = true;
  try {
    const body = {...flight(), waypoints: await routes.waypoints(), detail: f.detail.checked, ...wishes(), ...(f.guide.value && {guide: f.guide.value})};
    if (f.alternate.value) body.alternate = place('alternate');
    if (f.round.checked) {
      const {etd, eta, altitude_ft} = flightBack();
      body.return = {etd, eta, altitude_ft, waypoints: await routesBack.waypoints()};
    }
    const later = f.start.value === 'later', order = later ? {...body, brief_at: f.brief_at.value, cheap: f.cheap.value === 'yes'} : body;
    if (!await confirmed(order)) { button.disabled = false; return; }
    const made = await api(later ? 'plans' : 'documents', order);
    store('cavok-plan', {aircraft: body.aircraft, departure: body.departure, arrival: body.arrival, alternate: body.alternate || '', altitude: f.altitude.value, stops: stops.read(), round: f.round.checked, quality: f.quality.value, film: f.film.value, side: f.side.value, guide: f.guide.value, back_altitude: f.back_altitude.value, back_stops: f.round.checked ? backStops.read() : []});
    const used = Object.values(made.request.sites || {}), older = (recall('cavok-sites') || []).filter(s => !used.some(u => u.name === s.name));
    if (used.length) store('cavok-sites', [...used, ...older].slice(0, 20));
    if (!later) { location.href = 'document.html?id=' + made.id; return; }
    timed = button.disabled = false;
    $('#message').replaceChildren(el('p', {class: 'notice', role: 'status'}, `飛行予定に加えました。ブリーフィングは${clock(made.brief_at)}です。`, el('a', {href: '#planned'}, '飛行予定を見る')));
    refresh();
  } catch (error) { $('#message').replaceChildren(failure(error)); button.disabled = false; }
});

try {
  const [names, ai, own] = await Promise.all([api('stations'), api('options'), api('spots')]);
  known = names;
  spots = own.spots;
  const last = recall('cavok-plan') || {};
  form.elements.aircraft.value = last.aircraft || 'airplane';
  for (const role of Object.keys(ROLES)) {
    const select = form.elements[role], kept = last[role];
    select.closest('label').after(siteBox(role));
    choices(role);
    if (kept && typeof kept === 'object') sites[role].fill(kept);
    choose(role, kept && typeof kept === 'object' ? SITE : kept ?? '');
    select.onchange = () => choose(role, select.value);
  }
  for (const radio of form.elements.aircraft) radio.onchange = () => { Object.keys(ROLES).forEach(choices); stops.refresh(); backStops.refresh(); };
  form.elements.altitude.value = last.altitude || '';
  form.elements.performance.value = recall('cavok-performance') || 'jet';
  form.elements.performance.addEventListener('change', event => store('cavok-performance', event.target.value));
  form.elements.etd.value = when(120);
  form.elements.eta.value = when(210);
  form.elements.back_altitude.value = last.back_altitude || '';
  form.elements.round.checked = Boolean(last.round);
  stops.fill(last.stops || []);
  backStops.fill(last.back_stops || []);
  round();
  starting();
  tafs.want(wanted());
  for (const [role, name] of [['writer', '解析・解説のAI'], ['checker', '事実確認のAI']]) $('#ai').append(el('label', {}, name, el('select', {name: role})));
  options = ai;
  ({sides, labels} = ai);
  choicesOf = {writer: ai.writer.choices, checker: ai.checker.choices};
  const both = Boolean(sides.inhouse) && sides.external.writer !== 'none', usual = sides.inhouse && ai.writer.default === 'inhouse' ? 'inhouse' : 'external';
  form.elements.side.value = both && last.side in sides ? last.side : usual;
  $('#side').hidden = $('#side-note').hidden = !both;
  const pick = (name, label, options, chosen) => el('label', {}, label, el('select', {name}, options.map(([value, text]) => el('option', {value, selected: value === chosen}, text))));
  $('#guides').append(...chooser(last.guide));
  introductions($('#guides'), $('#voice-note'));
  $('#quality').append(...ai.quality.choices.toReversed().map(k => el('label', {}, el('input', {type: 'radio', name: 'quality', value: k, checked: k === (last.quality || ai.quality.default)}), ai.qualities[k])));
  $('#film').append(pick('length_of_film', '長さ', Object.entries(ai.length.choices), ai.length.default), el('p', {class: 'muted wide'}));
  switched();
  form.elements.film.value = last.film || 'no';
  checkers = ai.checker;
  cheaper = ai.cheap;
  checking();
  if (ai.writer.choices.length === 1) $('#quality').hidden = true;
  estimate();
  routes.changed();
  if (ai.writer.choices.length === 1) $('#message').append(el('p', {class: 'muted'}, ...(ai.mode === 'inhouse' ? ['部内の生成AIのサーバーが設定されていないため、図・電文・規則による注意点だけの資料になります。', el('a', {href: '/settings'}, '管理者が設定画面で入れます')]
    : ['AIのAPIキーがないため、図・電文・規則による注意点だけの資料になります。', el('a', {href: '/welcome'}, 'AIを使えるようにする')])));
} catch (error) { $('#message').replaceChildren(failure(error)); }
refresh();
