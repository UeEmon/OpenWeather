import {$, el, api, failure} from './common.js';

// The operator's own names for places, on the screen where the library is managed.
const FIELDS = [['name', '呼称', '例 北訓練海域', 20], ['reading', '読み（ひらがなかカタカナ。動画の音声で使う）', '例 きたくんれんかいいき', 40], ['aliases', '別の呼び方（「、」で区切って5つまで）', '例 北海域、エリア北', 120],
  ['where', '位置（緯度, 経度。空港の4文字コードや航空路の地点名でもよい）', '例 38.5, 139.2', 60]];
const form = $('#spot'), list = $('#spot-list'), find = $('#spot-find'), file = $('#spot-file'), said = (...nodes) => $('#spot-said').replaceChildren(...nodes);
let spots = [];

const done = text => said(el('p', {role: 'status'}, text));
const close = () => { form.hidden = true; form.replaceChildren(); };

function show(data) {
  spots = data.spots;
  close();
  paint();
}

async function send(path, body, text) {
  try { show(await api(path, body)); done(text); document.dispatchEvent(new Event('spots-changed')); }
  catch (error) { said(failure(error)); }
}

function edit(s = {}) {
  said();
  form.replaceChildren(el('h3', {}, s.id ? `「${s.name}」を直す` : '呼称を追加する'), el('div', {class: 'fields'}, FIELDS.map(([name, label, placeholder, maxlength]) => el('label', {class: 'wide'}, label,
    el('input', {type: 'text', name, placeholder, maxlength: String(maxlength), required: ['name', 'where'].includes(name), value: name === 'aliases' ? (s.aliases || []).join('、') : s[name] || ''}))),
  el('label', {class: 'wide'}, 'メモ（任意。目印や使い方など）', el('textarea', {name: 'note', maxlength: '300', rows: '3'}, s.note || ''))),
  el('div', {class: 'row'}, el('button', {class: 'button main'}, '保存'), el('button', {type: 'button', class: 'button plain', onclick: close}, 'やめる')));
  form.onsubmit = event => {
    event.preventDefault();
    const entry = Object.fromEntries(['name', 'reading', 'aliases', 'where', 'note'].map(k => [k, form.elements[k].value]));
    send('spots', s.id ? {...entry, id: s.id} : entry, '保存しました。');
  };
  form.hidden = false;
  form.scrollIntoView({block: 'center'});
  form.elements.name.focus();
}

function paint() {
  const words = $('input', find).value.trim().toLowerCase(), shown = spots.filter(s => !words || [s.name, s.reading, ...s.aliases, s.where, s.note].join(' ').toLowerCase().includes(words));
  find.hidden = spots.length < 8;
  list.replaceChildren(...(shown.length ? shown.map(s => el('li', {class: 'source'}, el('b', {}, s.name), s.reading && `（${s.reading}）`,
    el('div', {class: 'muted'}, [s.code ? `${s.code}（${s.lat}, ${s.lon}）` : `${s.lat}, ${s.lon}`, s.aliases.length && '別の呼び方 ' + s.aliases.join('、')].filter(Boolean).join('　')), s.note && el('div', {class: 'muted'}, s.note),
    el('div', {class: 'row'}, el('button', {type: 'button', class: 'button plain', onclick: () => edit(s)}, '直す'),
      el('button', {type: 'button', class: 'button plain', onclick: () => confirm(`「${s.name}」を消しますか。`) && send(`spots/${s.id}/delete`, {}, '消しました。')}, '消す')))) : [el('li', {class: 'muted'}, spots.length ? '当てはまる呼称はありません。' : 'まだ登録がありません。')]));
}

$('#spot-new').addEventListener('click', () => edit());
$('input', find).addEventListener('input', paint);
file.addEventListener('change', async () => {
  if (!file.files[0]) return;
  said(el('p', {class: 'working'}, '取り込んでいます'));
  try {
    const response = await fetch('/api/spots/import', {method: 'POST', headers: {'Content-Type': 'text/csv'}, body: file.files[0]}), data = await response.json();
    if (!response.ok) throw Error(data.error);
    show(data);
    done(`${data.count}件を取り込みました。`);
    document.dispatchEvent(new Event('spots-changed'));
  } catch (error) { said(failure(error)); }
  file.value = '';
});

api('me').then(({user}) => user?.role === 'admin' && api('spots/all').then(show)).catch(error => said(failure(error)));
