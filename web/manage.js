import {$, el, api, local, link, failure, header, passage} from './common.js';

header('/library');
const RULES = '規則';
const CONDITIONS = {ok: '使用中', failed: '取得できない', waiting: '取得待ち', off: '停止中'};
let sources = [], topics = [], timer;

const condition = s => !s.enabled ? 'off' : s.error ? 'failed' : s.waiting || !s.passages ? 'waiting' : 'ok';
const options = (select, items, keep = select.value) => { select.replaceChildren(...items.map(([value, text]) => el('option', {value}, text))); if (items.some(([v]) => v === keep)) select.value = keep; };
const say = (...nodes) => $('#said').replaceChildren(...nodes);

async function act(path, body, done) {
  try { show(await api('library/' + path, body)); say(done && el('p', {role: 'status'}, done) || ''); }
  catch (error) { say(failure(error)); }
}

function state(s) {
  const now = condition(s);
  if (now === 'failed') return `取得できません（${s.error}）。${s.passages ? '前に取った内容を使っています。' : ''}次は${local(s.next_at)}に試します。`;
  if (now === 'waiting') return s.passages ? '更新を確かめています。' : '取得を待っています。';
  if (now === 'off') return '検索にも解析にも使いません。';
  return `${s.passages}か所　${s.url ? '確認' : '追加'} ${local(s.fetched_at)}`;
}

function edit(s, row) {
  const form = el('form', {class: 'stack'}, el('div', {class: 'fields'}, el('label', {}, '資料の名前', el('input', {type: 'text', name: 'title', maxlength: '100', required: true, value: s.title})),
    el('label', {}, '分類', el('select', {name: 'topic'}, topics.map(t => el('option', {value: t, selected: t === s.topic}, t))))),
  el('div', {class: 'row'}, el('button', {class: 'button'}, '保存'), el('button', {type: 'button', class: 'button plain', onclick: list}, 'やめる')));
  form.addEventListener('submit', event => { event.preventDefault(); act(`${s.id}/change`, {title: form.elements.title.value, topic: form.elements.topic.value}, '保存しました。'); });
  row.replaceChildren(form);
  form.elements.title.focus();
}

function line(s) {
  const now = condition(s), button = (text, onclick) => el('button', {type: 'button', class: 'button plain', onclick}, text);
  const row = el('li', {class: 'source'}, el('div', {}, link(s.url, s.title), now !== 'ok' && el('span', {class: 'level ' + (now === 'failed' ? 'warning' : 'info'), style: 'margin-left:8px'}, CONDITIONS[now])),
    el('div', {class: 'muted'}, [s.publisher, s.version].filter(Boolean).join('　')), el('div', {class: 'muted'}, state(s)),
    el('div', {class: 'row'}, s.passages > 0 && button('中身を見る', () => open(s)),
      s.url && s.enabled && !s.waiting && button('今すぐ更新', () => act(`${s.id}/again`, {})),
      s.origin === 'own' && button('名前と分類', () => edit(s, row)),
      button(s.enabled ? '使うのを止める' : 'また使う', () => act(`${s.id}/change`, {enabled: !s.enabled}, s.enabled ? `「${s.title}」を止めました。` : `「${s.title}」をまた使います。`)),
      ['own', 'law'].includes(s.origin) && button('消す', () => confirm(`「${s.title}」を消しますか。`) && act(`${s.id}/delete`, {}, '消しました。'))));
  return row;
}

function list() {
  const topic = $('#topic').value, wanted = $('#condition').value;
  const shown = sources.filter(s => (!topic || s.topic === topic) && (!wanted || condition(s) === wanted));
  const groups = shown.reduce((m, s) => m.set(s.topic, [...(m.get(s.topic) || []), s]), new Map()), was = new Set([...document.querySelectorAll('#sources details[open]')].map(d => d.dataset.topic));
  $('#sources').replaceChildren(...(shown.length ? [...groups].map(([name, items]) => el('details', {'data-topic': name, open: Boolean(topic || wanted) || was.has(name)}, el('summary', {}, `${name}（${items.length}）`), el('ul', {}, items.map(line)))) : [el('p', {}, '当てはまる資料はありません。')]));
}

function show(data) {
  sources = data.sources;
  topics = data.topics || topics;
  const count = sources.reduce((m, s) => { m[condition(s)] = (m[condition(s)] || 0) + 1; return m; }, {});
  $('#state').replaceChildren(el('p', {}, `全${sources.length}件　` + Object.entries(CONDITIONS).filter(([k]) => count[k]).map(([k, name]) => `${name} ${count[k]}件`).join('　')),
    count.failed ? el('button', {type: 'button', class: 'button', onclick: () => act('again', {})}, '取得できない資料をもう一度取る') : '');
  options($('#topic'), [['', '全て'], ...[...new Set(sources.map(s => s.topic))].map(t => [t, t])]);
  options($('#condition'), [['', '全て'], ...Object.entries(CONDITIONS)]);
  const upload = $('#upload').elements;
  options(upload.topic, topics.map(t => [t, t]), upload.topic.value || RULES);
  options(upload.replace, [['', '差し替えない'], ...sources.filter(s => s.origin === 'own').map(s => [s.id, s.title])]);
  if (!$('#sources form')) list();
  clearTimeout(timer);
  if (count.waiting) timer = setTimeout(() => api('library').then(show, () => {}), 5000);
}

async function open(s) {
  const box = $('#contents'), view = $('.view', box);
  $('.bar p', box).textContent = s.title;
  view.replaceChildren();
  view.scrollTop = 0;
  if (!box.open) box.showModal();
  const more = async start => {
    try {
      const {passages, total} = await api(`library/${s.id}?start=${start}`), end = start + passages.length;
      view.append(...passages.map(p => { const node = passage(p); node.open = true; return node; }),
        end < total && passages.length ? el('button', {type: 'button', class: 'button', onclick: e => { e.target.remove(); more(end); }}, `続きを見る（${end}/${total}）`) : '');
    } catch (error) { view.append(failure(error)); }
  };
  more(0);
}
$('#contents .bar button').addEventListener('click', () => $('#contents').close());

$('#topic').addEventListener('change', list);
$('#condition').addEventListener('change', list);

$('#law').addEventListener('submit', async event => {
  event.preventDefault();
  const box = $('#laws');
  box.replaceChildren(el('p', {class: 'working'}, '探しています'));
  try {
    const {laws} = await api('laws?q=' + encodeURIComponent(event.target.elements.q.value));
    const held = new Set(sources.map(s => s.url));
    box.replaceChildren(laws.length ? el('ul', {}, laws.map(x => { const url = 'https://laws.e-gov.go.jp/law/' + x.id, said = el('div', {class: 'row'});
      const add = async () => {
        try { show(await api('library/law', {id: x.id})); said.replaceChildren(el('span', {class: 'muted'}, '追加しました。本文を取っています。')); }
        catch (error) { said.replaceChildren(failure(error)); }
      };
      said.append(held.has(url) ? el('span', {class: 'muted'}, 'もう入っています') : el('button', {type: 'button', class: 'button plain', onclick: add}, '追加する'));
      return el('li', {class: 'source'}, link(url, x.title), el('div', {class: 'muted'}, x.number), said); })) : el('p', {}, '見つかりませんでした。正式な名前の一部を入れてください。'));
  } catch (error) { box.replaceChildren(failure(error)); }
});

const upload = $('#upload');
upload.elements.file.addEventListener('change', () => { const f = upload.elements.file.files[0]; if (f && !upload.elements.name.value) upload.elements.name.value = f.name.replace(/\.[^.]+$/, '').slice(0, 100); });
upload.elements.replace.addEventListener('change', () => { const old = sources.find(s => s.id === upload.elements.replace.value); if (old) { upload.elements.name.value = old.title; upload.elements.topic.value = old.topic; } });
upload.addEventListener('submit', async event => {
  event.preventDefault();
  const said = upload.lastElementChild, button = $('button', upload), {file, name, topic, replace} = upload.elements;
  button.disabled = true;
  said.replaceChildren(el('p', {class: 'working'}, '文字を取り出しています'));
  try {
    const response = await fetch('/api/library', {method: 'POST', body: file.files[0], headers: {'Content-Type': 'application/octet-stream', 'X-Name': encodeURIComponent(name.value), 'X-Topic': encodeURIComponent(topic.value), ...(replace.value && {'X-Replace': replace.value})}});
    const data = await response.json();
    if (!response.ok) throw Error(data.error);
    upload.reset();
    show(data);
    said.replaceChildren(el('p', {role: 'status'}, '追加しました。'));
  } catch (error) { said.replaceChildren(failure(error)); }
  button.disabled = false;
});

for (const name of ['spots-changed', 'readings-changed']) document.addEventListener(name, () => api('library').then(show, () => {}));

api('me').then(({user}) => {
  const admin = user?.role === 'admin';
  $('#all').hidden = !admin;
  $('#refused').hidden = admin;
  return admin && api('library').then(show);
}).catch(error => { $('#all').hidden = false; say(failure(error)); });
