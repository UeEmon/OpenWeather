// Correction cases: what the organisation's own AI got wrong, confirmed by an administrator, and given back to it as a warning.
import {$, el, api, clock, failure} from './common.js';
import {measured, measure} from './measure.js';

const wanted = new URLSearchParams(location.search);

const box = $('#cases'), list = el('ul', {}), place = el('div', {'aria-live': 'polite'});
let held;

export const ready = api('cases').then(async data => {
  if (!data.usable) return false;
  box.hidden = false;
  box.append(el('p', {class: 'muted'}, '部内の生成AIが間違えた読み方と、正しい読み方をためます。管理者が原図で確かめて「確認して使う」を押したものだけを、似た天気の資料を作るときの注意として、部内の生成AIに渡します。数値は伏せます。外部の生成AIには渡しません。'),
    el('div', {class: 'row'}, el('button', {type: 'button', class: 'button plain', onclick: () => edit({})}, '訂正事例を書く')), place, list);
  show(data);
  practice().then(measure);
  if (wanted.get('practice')) await fromPractice(wanted.get('practice'), Number(wanted.get('n')));
  return true;
}).catch(error => { box.hidden = false; box.append(failure(error)); return false; });

function show(data) {
  held = data;
  list.replaceChildren(...(data.cases.length ? data.cases.map(entry) : [el('li', {class: 'muted'}, '訂正事例はまだありません。下の「届いたもの」の「直してほしい」の評価からも作れます。')]));
}

function entry(c) {
  const said = el('div', {'aria-live': 'polite'}), act = async what => { try { show(await api(`cases/${c.id}/${what}`, {})); } catch (error) { said.replaceChildren(failure(error)); } };
  const button = (name, run) => el('button', {type: 'button', class: 'button plain', onclick: run}, name);
  return el('li', {class: 'told'}, el('p', {}, el('span', {class: 'level ' + (c.state === 'waiting' ? 'caution' : 'info')}, held.states[c.state]), el('b', {}, `${held.charts[c.chart]}　${c.kind}`)),
    el('p', {class: 'words'}, el('b', {}, '誤り　'), c.wrong), el('p', {class: 'words'}, el('b', {}, '正しい読み方　'), c.right), el('p', {class: 'words'}, el('b', {}, '根拠　'), c.basis),
    el('p', {class: 'muted'}, [`天気の型: ${c.weather.join('・') || '問わない'}`, `書いた人: ${c.made_by}`, c.confirmed_by && `確認: ${c.confirmed_by} ${clock(c.confirmed_at)}`].filter(Boolean).join('　')),
    el('div', {class: 'row'}, c.state === 'used' ? button('休ませる', () => act('rest')) : button('確認して使う', () => confirm('誤りと正しい読み方を、原図かデータで確かめましたか。部内の生成AIに渡します。') && act('use')),
      button('直す', () => edit(c)), button('消す', () => confirm('この訂正事例を消しますか。元に戻せません。') && act('delete'))), said);
}

function edit(c) {
  const pick = (name, label, choices, value) => el('label', {}, label, el('select', {name}, choices.map(([k, words]) => el('option', {value: k, selected: k === value}, words))));
  const write = (name, label, most, hint) => { const area = el('textarea', {name, rows: '3', maxlength: String(most), required: true, placeholder: hint}); area.value = (c[name] || '').slice(0, most); return el('label', {}, label, area); };
  const said = el('div', {'aria-live': 'polite'});
  const form = el('form', {class: 'stack notice', onsubmit: async event => {
    event.preventDefault();
    const {chart, kind, wrong, right, basis} = form.elements, weather = [...form.querySelectorAll('[name=weather]:checked')].map(i => i.value);
    try {
      show(await api('cases', {...(c.id ? {id: c.id} : {}), chart: chart.value, kind: kind.value, weather, wrong: wrong.value, right: right.value, basis: basis.value}));
      place.replaceChildren(el('p', {role: 'status'}, '「確認待ち」で保存しました。原図で確かめてから、「確認して使う」を押してください。'));
    } catch (error) { said.replaceChildren(failure(error)); }
  }}, el('h3', {}, c.id ? '訂正事例を直す' : '訂正事例を書く'),
    el('div', {class: 'fields'}, pick('chart', '図', Object.entries(held.charts), c.chart || ''), pick('kind', '間違えたもの', held.kinds.map(k => [k, k]), c.kind || held.kinds.at(-1))),
    el('fieldset', {class: 'ticks'}, el('legend', {}, '天気の型（同じ型の日に渡す。付けなければ、いつでも渡す）'), held.weather.map(w => el('label', {class: 'check'}, el('input', {type: 'checkbox', name: 'weather', value: w, checked: (c.weather || []).includes(w)}), w))),
    write('wrong', '誤っていた文（誤った所だけ）', 600, '例 ジェット気流の軸は経路の北側にあり、経路は軸の南側を通ります'), write('right', '正しい読み方', 600, '例 軸は経路の南側にある。等風速線の極大をつなぎ、経路の線と緯度を比べる'),
    write('basis', '根拠（何で確かめたか）', 400, '例 300hPa天気図の原図と、数値予報の計算'),
    el('div', {class: 'row'}, el('button', {class: 'button'}, '保存'), el('button', {type: 'button', class: 'button plain', onclick: () => place.replaceChildren()}, 'やめる')), said);
  place.replaceChildren(form);
  box.scrollIntoView();
  form.elements.wrong.focus({preventScroll: true});
}

// A rating that says something is wrong becomes a draft. The person still has to cut it down and say what is right.
export async function from(f) {
  const kind = f.target?.match(/^chart-chart:([a-z]+)/)?.[1];
  let weather = [];
  if (f.open_document) try { ({weather} = await api(`documents/${f.document}/weather`)); } catch { /* it can be ticked by hand */ }
  edit({chart: kind in held.charts ? kind : '', wrong: f.quote, right: f.comment, weather});
}

// The same from an objection of another AI to a practice document, which a person has found right.
async function fromPractice(did, n) {
  try {
    const issue = (await api('documents/' + did)).review?.issues?.[n];
    if (issue?.verdict !== 'right' || (await api('practice')).documents.find(d => d.id === did)?.problem) return;
    const {weather} = await api(`documents/${did}/weather`);
    edit({chart: issue.chart, kind: issue.kind, wrong: issue.quote, right: issue.right, basis: issue.basis, weather});
  } catch (error) { place.replaceChildren(failure(error)); }
}

// Practice documents: made-up flights on public data, whose errors an AI of a company may look for.
async function practice() {
  const part = el('div', {class: 'stack'}), said = el('div', {'aria-live': 'polite'});
  box.append(part);
  const draw = data => part.replaceChildren(el('div', {class: 'stack'}, el('h3', {}, '練習用の資料'),
    el('p', {class: 'muted'}, '部内の生成AIの誤りを探すための資料です。飛行はプログラムが作る架空のもので、NOTAM、SWIMの電文、手入力のTAF、追加した資料、地点の呼称は使いません。この資料に限り、外部の生成AIに誤りを指摘させられます。'),
    el('div', {class: 'row'}, el('button', {type: 'button', class: 'button plain', onclick: async event => {
      event.target.disabled = true;
      try { await api('practice', {}); draw(await api('practice')); } catch (error) { said.replaceChildren(failure(error)); event.target.disabled = false; }
    }}, '練習用の資料を作る')), said,
    data.documents.length > 0 && el('ul', {}, data.documents.map(d => {
      const count = v => d.issues.filter(x => (x || null) === v).length;
      return el('li', {}, el('a', {href: 'document.html?id=' + d.id}, `${d.request.names.departure} → ${d.request.names.arrival}　${clock(d.request.etd)}`), `　${d.step === 'done' ? '完成' : d.label}`,
        d.review === 'running' ? '　指摘を待っています' : d.review === 'done' && `　指摘${d.issues.length}件（正しい${count('right')}・誤り${count('wrong')}・未判定${count(null)}）`, d.problem ? '　問題集' : d.step === 'done' && !count('right') && [' ', el('button', {type: 'button', class: 'button plain', onclick: async event => {
          event.target.disabled = true;
          try { measured(await api('measure/problem/' + d.id, {})); draw(await api('practice')); } catch (error) { said.replaceChildren(failure(error)); event.target.disabled = false; }
        }}, '問題集に入れる')]);
    }))));
  try { draw(await api('practice')); } catch (error) { part.replaceChildren(failure(error)); }
}
