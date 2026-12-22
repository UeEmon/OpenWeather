import {$, el, api, clock, level, failure, header} from './common.js';

header('/');
const form = $('#plan'), list = $('#list');
let stations = {}, timer;

function when(minutes) {  // a wall-clock value for Japan, whatever the phone's own time zone is
  const step = 600000, t = new Date(Math.ceil((Date.now() + minutes * 60000) / step) * step + 9 * 3600000);
  return t.toISOString().slice(0, 16);
}

function row(item) {
  const r = item.request, busy = !['done', 'failed'].includes(item.step);
  const count = item.progress?.[1] ? `（${item.progress[0]}/${item.progress[1]}）` : '';
  return el('li', {}, el('a', {href: 'document.html?id=' + item.id},
    el('b', {}, `${stations[r.departure] || r.departure} → ${stations[r.arrival] || r.arrival}`),
    el('div', {}, `${clock(r.etd)}〜${clock(r.eta).split(' ')[1]}`, r.altitude_ft && `　${level(r.altitude_ft)}`),
    el('span', {class: 'state ' + (item.step === 'failed' ? 'failed' : busy ? 'busy' : '')}, busy ? item.label + count : item.step === 'failed' ? '失敗' : `${clock(item.created_at)} 作成${item.video?.step === 'done' ? '・動画あり' : ''}`)));
}

async function refresh() {
  clearTimeout(timer);
  try {
    const {documents} = await api('documents');
    list.replaceChildren(...(documents.length ? documents.map(row) : [el('li', {class: 'muted'}, 'まだありません。飛行計画から作ると、ここに並びます。')]));
    if (documents.some(d => !['done', 'failed'].includes(d.step))) timer = setTimeout(refresh, 3000);
  } catch (error) { list.replaceChildren(failure(error)); }
}

function waypoints(text) {
  return text.split('\n').map(l => l.trim()).filter(Boolean).map((line, i) => {
    const [lat, lon, ...name] = line.split(/[,、，\s]+/);
    if (!name || !Number.isFinite(+lat) || !Number.isFinite(+lon) || lon === undefined) throw Error(`経由地点の${i + 1}行目は「緯度, 経度, 名前」の形で入れてください。`);
    return {lat: +lat, lon: +lon, ...(name.length ? {name: name.join(' ')} : {})};
  });
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  const button = $('button.main', form), f = form.elements;
  $('#message').replaceChildren();
  button.disabled = true;
  try {
    const body = {departure: f.departure.value, arrival: f.arrival.value, etd: f.etd.value, eta: f.eta.value, waypoints: waypoints(f.waypoints.value), detail: f.detail.checked,
      ai: {writer: f.writer.value, checker: f.checker.value}};
    if (f.alternate.value) body.alternate = f.alternate.value;
    if (f.altitude.value) body.altitude_ft = Math.round(+f.altitude.value);
    const made = await api('documents', body);
    localStorage.setItem('cavok-plan', JSON.stringify({departure: body.departure, arrival: body.arrival, alternate: f.alternate.value, altitude: f.altitude.value}));
    location.href = 'document.html?id=' + made.id;
  } catch (error) { $('#message').replaceChildren(failure(error)); button.disabled = false; }
});

try {
  const [names, ai] = await Promise.all([api('stations'), api('options')]);
  stations = names;
  let last = {};
  try { last = JSON.parse(localStorage.getItem('cavok-plan')) || {}; } catch { /* first visit or blocked storage */ }
  for (const role of ['departure', 'arrival', 'alternate']) {
    const select = form.elements[role];
    if (role === 'alternate') select.append(el('option', {value: ''}, 'なし'));
    for (const [code, name] of Object.entries(names)) select.append(el('option', {value: code}, `${name} ${code}`));
    select.value = last[role] ?? {departure: 'RJTT', arrival: 'RJFF', alternate: ''}[role];
  }
  form.elements.altitude.value = last.altitude || '';
  form.elements.etd.value = when(120);
  form.elements.eta.value = when(210);
  for (const [role, name] of [['writer', '解析・解説のAI'], ['checker', '事実確認のAI']]) {
    $('#ai').append(el('label', {}, name, el('select', {name: role}, ai[role].choices.map(c => el('option', {value: c, selected: c === ai[role].default}, ai.labels[c])))));
  }
  if (ai.writer.choices.length === 1) $('#message').append(el('p', {class: 'muted'}, 'AIのAPIキーがないため、図・電文・規則による注意点だけの資料になります。', el('a', {href: '/settings'}, '設定でキーを入れる')));
} catch (error) { $('#message').replaceChildren(failure(error)); }
refresh();
