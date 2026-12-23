import {$, el, api, local, link, failure, header, passage} from './common.js';

header('/library');
let admin = false;  // the library is shared, so only an administrator changes it
const LEVELS = {standard: '標準', plan: '計画による', detail: '詳細'};

function show({sources}) {
  const groups = Map.groupBy ? Map.groupBy(sources, s => s.topic) : sources.reduce((m, s) => m.set(s.topic, [...(m.get(s.topic) || []), s]), new Map());
  $('#sources').replaceChildren(el('p', {class: 'muted'}, `${sources.filter(s => s.passages).length}/${sources.length}件が検索できます。気象庁などの資料は、30日ごとに更新を確かめます。空港の気候は、その空港の資料を作ると加わります。`),
    ...[...groups].map(([topic, items]) => el('details', {open: topic === '追加した資料'}, el('summary', {}, `${topic}（${items.length}）`),
      el('table', {}, el('tbody', {}, items.map(s => el('tr', {}, el('td', {}, link(s.url, s.title), el('div', {class: 'muted'}, s.publisher)),
        el('td', {}, s.passages ? `${s.passages}か所` : s.error ? `取得できません（${s.error}）` : '取得待ち', el('div', {class: 'muted'}, s.fetched_at && local(s.fetched_at)),
          admin && s.origin === 'own' && el('button', {class: 'button plain', onclick: async () => { if (confirm(`「${s.title}」を消しますか。`)) show(await api(`library/${s.id}/delete`, {})); }}, '消す')))))))));
}

$('#search').addEventListener('submit', async event => {
  event.preventDefault();
  const box = $('#found');
  box.replaceChildren(el('p', {class: 'working'}, '調べています'));
  try {
    const {found} = await api('library/search?q=' + encodeURIComponent(event.target.elements.q.value));
    box.replaceChildren(...(found.length ? found.map(passage) : [el('p', {}, '見つかりませんでした。別の言葉で調べてください。')]));
    if (found[0]) box.firstChild.open = true;
  } catch (error) { box.replaceChildren(failure(error)); }
});

const upload = $('#upload');
upload.elements.file.addEventListener('change', () => { const f = upload.elements.file.files[0]; if (f && !upload.elements.name.value) upload.elements.name.value = f.name.replace(/\.[^.]+$/, '').slice(0, 100); });
upload.addEventListener('submit', async event => {
  event.preventDefault();
  const said = upload.lastElementChild, button = $('button', upload);
  button.disabled = true;
  said.replaceChildren(el('p', {class: 'working'}, '文字を取り出しています'));
  try {
    const response = await fetch('/api/library', {method: 'POST', headers: {'Content-Type': 'application/octet-stream', 'X-Name': encodeURIComponent(upload.elements.name.value)}, body: upload.elements.file.files[0]});
    const data = await response.json();
    if (!response.ok) throw Error(data.error);
    upload.reset();
    said.replaceChildren(el('p', {role: 'status'}, '追加しました。'));
    show(data);
  } catch (error) { said.replaceChildren(failure(error)); }
  button.disabled = false;
});

api('me').then(({user}) => { admin = user?.role === 'admin'; $('#own').hidden = !admin; return api('library'); }).then(show, error => $('#sources').replaceChildren(failure(error)));
fetch('guide.json').then(r => r.json()).then(groups => $('#guide').replaceChildren(...groups.map(g => el('details', {}, el('summary', {}, g.label),
  g.items.map(i => el('div', {class: 'passage'}, el('b', {}, link(i.url, i.name)), el('span', {class: 'muted'}, `　${LEVELS[i.level]}　${i.provider}　${i.update}`), el('p', {}, i.use), el('p', {class: 'muted'}, i.how)))))));
