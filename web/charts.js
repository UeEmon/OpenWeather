import {$, el, api, link, failure, header} from './common.js';

header('/charts');
const viewer = $('#viewer'), airport = el('select'), cards = new Map();
let atlas, open;

const jst = seconds => new Date(seconds * 1000).toLocaleString('ja-JP', {timeZone: 'Asia/Tokyo', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'});
const picture = (v, kind) => `/api/atlas/${v.id}.${kind}?v=${Math.round(v.fetched)}`;
const when = v => v.valid ? `対象 ${jst(v.valid)}` : v.base ? `初期時刻 ${jst(v.base)}` : v.modified_at ? `気象庁の更新 ${jst(v.modified_at)}` : '';

function remember(key, value) {
  try {
    if (value === undefined) return localStorage.getItem(key);
    localStorage.setItem(key, value);
  } catch { return null; }
}

function card(item) {
  const box = el('figure', {class: 'chart'}), several = item.variants.length > 1;
  const select = several && el('select', {'aria-label': item.name + 'の種類', onchange: () => draw(+select.value)}, item.variants.map((v, i) => el('option', {value: String(i)}, v.label)));
  const body = el('div'), info = el('div');
  let at = 0;

  function draw(index) {
    at = index;
    const v = item.variants[at];
    if (several) select.value = String(at);
    remember('chart-' + item.id, v.id);
    body.replaceChildren(v.fetched
      ? el('button', {type: 'button', onclick: () => zoom(item, at), 'aria-label': `${item.name} ${v.label}を大きく見る`}, el('img', {src: picture(v, 'jpg'), alt: '', loading: 'lazy'}))
      : el('p', {class: 'none'}, v.error || (v.checked ? '取得できていません' : '取得を待っています')));
    info.replaceChildren(el('p', {class: 'time'}, [when(v), v.note].filter(Boolean).join('　')),
      v.fetched && v.error ? el('p', {class: 'time'}, el('em', {}, `最新か確認できていません（${v.error}）`)) : '',
      el('p', {class: 'credit'}, `${item.credit}　`, link(item.page, '元のページ'), v.url && v.url !== item.page && !item.edited && v.fetched ? ['　', link(v.url, '元の図')] : ''));
  }

  const kept = item.variants.findIndex(v => v.id === remember('chart-' + item.id));
  box.append(el('h3', {}, item.name), several ? select : '', body, el('figcaption', {}, info, el('p', {class: 'muted'}, item.what)));
  draw(Math.max(0, kept));
  cards.set(item.id, {item, draw, get at() { return at; }});
  return box;
}

function zoom(item, index) {
  const v = item.variants[index], ready = item.variants.filter(x => x.fetched);
  open = {item, index};
  $('img', viewer).src = picture(v, 'png');
  $('img', viewer).alt = `${item.name} ${v.label}`;
  $('.bar p', viewer).textContent = [item.name, item.variants.length > 1 && v.label, when(v)].filter(Boolean).join('　');
  $('.steps', viewer).hidden = ready.length < 2;
  $('.steps span', viewer).textContent = `${ready.indexOf(v) + 1} / ${ready.length}`;
  if (!viewer.open) {
    size(false);
    viewer.showModal();
  }
}

function size(large) {
  $('.view', viewer).classList.toggle('large', large);
  $('[data-size]', viewer).textContent = large ? '全体' : '拡大';
}

function step(by) {
  const all = open.item.variants;
  let next = open.index;
  do next = (next + by + all.length) % all.length; while (!all[next].fetched);
  cards.get(open.item.id).draw(next);
  zoom(open.item, next);
}

$('[data-close]', viewer).onclick = () => viewer.close();
$('[data-size]', viewer).onclick = () => size(!$('.view', viewer).classList.contains('large'));
for (const button of viewer.querySelectorAll('[data-step]')) button.onclick = () => step(+button.dataset.step);
viewer.onkeydown = event => { if (!$('.steps', viewer).hidden && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) step(event.key === 'ArrowLeft' ? -1 : 1); };

function pick(code) {
  for (const {item, draw} of cards.values()) {
    const index = item.group === 'aerodrome' ? item.variants.findIndex(v => v.id.endsWith('-' + code)) : -1;
    if (index >= 0) draw(index);
  }
}

function progress() {
  const checked = Math.max(...atlas.items.flatMap(i => i.variants.map(v => v.checked || 0)));
  $('#state').textContent = `${atlas.total}枚を自動で取得し、20分〜1時間ごとに更新を確かめています。` + (atlas.ready < atlas.total ? `今あるのは${atlas.ready}枚です。` : '') + (checked ? `最後の確認は${jst(checked)}です。` : '');
}

function show(data) {
  atlas = data;
  progress();
  cards.clear();
  $('#jump').replaceChildren(...Object.entries(data.groups).map(([id, name]) => el('a', {href: '#' + id}, name)));
  $('#groups').replaceChildren(...Object.entries(data.groups).map(([id, name]) => el('section', {class: 'sheet', id},
    el('h2', {}, name), id === 'aerodrome' && el('label', {class: 'find'}, '空港（下の3つの図がまとめて切り替わります）', airport), el('div', {class: 'charts'}, data.items.filter(i => i.group === id).map(card)))));
}

// New pictures appear when the screen is looked at again; nothing moves while a chart is open.
let read = Date.now();
document.addEventListener('visibilitychange', () => {
  if (document.hidden || viewer.open || Date.now() - read < 300000) return;
  read = Date.now();
  const place = scrollY;
  api('atlas').then(data => { show(data); scrollTo(0, place); }, () => {});
});

Promise.all([api('atlas'), api('stations')]).then(([data, {places: stations}]) => {
  airport.replaceChildren(...Object.entries(stations).filter(([, p]) => p.jma.includes('comment') || p.jma.includes('table')).map(([code, {name}]) => el('option', {value: code}, `${name}（${code}）`)));
  show(data);
  const kept = remember('chart-airport');
  airport.value = stations[kept] ? kept : 'RJTT';
  airport.onchange = () => { remember('chart-airport', airport.value); pick(airport.value); };
  if (!stations[kept]) pick('RJTT');
  if (location.hash) $(location.hash)?.scrollIntoView();
}, error => $('#state').replaceChildren(failure(error)));
