import {$, el, api, failure} from './common.js';

// How figures and words are read aloud, on the screen where the library is managed: the rules, a trial, and the operator's own words.
const form = $('#reading'), list = $('#reading-list'), file = $('#reading-file'), said = (...nodes) => $('#reading-said').replaceChildren(...nodes);
let kinds = [];

const close = () => { form.hidden = true; form.replaceChildren(); };
const changed = text => { said(el('p', {role: 'status'}, text)); document.dispatchEvent(new Event('readings-changed')); };

function show(data) {
  kinds = data.kinds;
  close();
  $('#reading-book').replaceChildren(...data.chapters.map(c => el('details', {}, el('summary', {}, c.title), c.rules.map(r => el('div', {class: 'source'}, el('b', {}, `${r.number} ${r.title}`), el('p', {}, r.text),
    r.examples.length > 0 && el('ul', {class: 'pairs'}, r.examples.map(([written, read]) => el('li', {}, el('span', {}, written), el('span', {class: 'muted'}, read)))))))));
  list.replaceChildren(...(data.words.length ? data.words.map(w => el('li', {class: 'source'}, el('b', {}, w.name), `　${w.reading}`, el('div', {class: 'muted'}, [w.kind, w.note].filter(Boolean).join('　')),
    el('div', {class: 'row'}, el('button', {type: 'button', class: 'button plain', onclick: () => edit(w)}, '直す'),
      el('button', {type: 'button', class: 'button plain', onclick: () => confirm(`「${w.name}」の読みを消しますか。`) && send(`readings/${w.id}/delete`, {}, '消しました。')}, '消す')))) : [el('li', {class: 'muted'}, 'まだ登録がありません。')]));
}

async function send(path, body, text) {
  try { show(await api(path, body)); changed(text); }
  catch (error) { said(failure(error)); }
}

function edit(w = {}) {
  const field = (name, label, placeholder, maxlength) => el('label', {class: 'wide'}, label, el('input', {type: 'text', name, placeholder, maxlength: String(maxlength), required: name !== 'note', value: w[name] || ''}));
  said();
  form.replaceChildren(el('h3', {}, w.id ? `「${w.name}」の読みを直す` : '読みを追加する'), el('div', {class: 'fields'}, field('name', '書き方（字幕や資料に出る形）', '例 新田原', 30), field('reading', '読み（ひらがなかカタカナ）', '例 にゅうたばる', 60),
    el('label', {class: 'wide'}, '分類', el('select', {name: 'kind'}, kinds.map(k => el('option', {value: k, selected: k === (w.kind || kinds.at(-1))}, k)))), field('note', 'メモ（任意）', '', 300)),
  el('div', {class: 'row'}, el('button', {class: 'button main'}, '保存'), el('button', {type: 'button', class: 'button plain', onclick: close}, 'やめる')));
  form.onsubmit = event => {
    event.preventDefault();
    const entry = Object.fromEntries(['name', 'reading', 'kind', 'note'].map(k => [k, form.elements[k].value]));
    send('readings', w.id ? {...entry, id: w.id} : entry, '保存しました。');
  };
  form.hidden = false;
  form.scrollIntoView({block: 'center'});
  form.elements.name.focus();
}

$('#reading-new').addEventListener('click', () => edit());
$('#reading-try').addEventListener('submit', async event => {
  event.preventDefault();
  const out = $('output', event.target);
  try { out.replaceChildren((await api('readings/try?q=' + encodeURIComponent(event.target.elements.q.value))).read); }
  catch (error) { out.replaceChildren(failure(error)); }
});
file.addEventListener('change', async () => {
  if (!file.files[0]) return;
  said(el('p', {class: 'working'}, '取り込んでいます'));
  try {
    const response = await fetch('/api/readings/import', {method: 'POST', headers: {'Content-Type': 'text/csv'}, body: file.files[0]}), data = await response.json();
    if (!response.ok) throw Error(data.error);
    show(data);
    changed(`${data.count}件を取り込みました。`);
  } catch (error) { said(failure(error)); }
  file.value = '';
});

api('me').then(({user}) => user?.role === 'admin' && api('readings').then(show)).catch(error => said(failure(error)));
