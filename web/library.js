import {$, el, api, link, failure, header, passage} from './common.js';

header('/library');
const LEVELS = {standard: '標準', plan: '計画による', detail: '詳細'};

function show({sources}) {
  const ready = sources.filter(s => s.enabled && s.passages), groups = ready.reduce((m, s) => m.set(s.topic, [...(m.get(s.topic) || []), s]), new Map());
  $('#sources').replaceChildren(el('p', {class: 'muted'}, `${ready.length}件。空港の気候は、その空港の資料を作ると加わります。`),
    ...[...groups].map(([topic, items]) => el('details', {}, el('summary', {}, `${topic}（${items.length}）`),
      el('ul', {}, items.map(s => el('li', {class: 'source'}, link(s.url, s.title), el('div', {class: 'muted'}, [s.publisher, s.version].filter(Boolean).join('　'))))))));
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

api('me').then(({user}) => { $('#manage').hidden = user?.role !== 'admin'; return api('library'); }).then(show, error => $('#sources').replaceChildren(failure(error)));
fetch('guide.json').then(r => r.json()).then(groups => $('#guide').replaceChildren(...groups.map(g => el('details', {}, el('summary', {}, g.label),
  g.items.map(i => el('div', {class: 'passage'}, el('b', {}, link(i.url, i.name)), el('span', {class: 'muted'}, `　${LEVELS[i.level]}　${i.provider}　${i.update}`), el('p', {}, i.use), el('p', {class: 'muted'}, i.how)))))));
