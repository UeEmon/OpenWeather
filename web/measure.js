// The same problems every time: what the organisation's own AI gets wrong with its present model, settings and correction cases.
import {$, el, api, clock, failure} from './common.js';

const part = el('div', {class: 'stack', id: 'measure'}), said = el('div', {'aria-live': 'polite'});
let timer, names = {};

export async function measure() {
  $('#cases').append(part);
  try { measured(await api('measure')); } catch (error) { part.replaceChildren(failure(error)); }
}

const go = (path, body = {}) => async event => {
  event.target.disabled = true;
  try { said.replaceChildren(); measured(await api(path, body)); } catch (error) { said.replaceChildren(failure(error)); event.target.disabled = false; }
};
const button = (name, run) => el('button', {type: 'button', class: 'button plain', onclick: run}, name);
const flight = id => names[id] ? `${names[id].names.departure} → ${names[id].names.arrival}　${clock(names[id].etd)}` : '消した問題';

function lines(r) {
  return el('li', {}, el('b', {}, flight(r.id)), `　${r.seconds}秒`, !r.ok ? el('p', {}, `解説を作れませんでした。${r.error}`) : [
    el('p', {}, `解説のない図と項目 ${r.bare?.length || 0}　誤って書いた文 ${r.cut.length}　書き漏らし ${r.added.length}　わざと入れた誤りの発見 ${r.found}/${r.planted}`),
    r.cut.length > 0 && el('ul', {}, r.cut.map(t => el('li', {}, t))), r.added.length > 0 && el('p', {class: 'muted'}, '書き漏らし: ' + r.added.join('、'))]);
}

const SET = [['effort', '考える長さ'], ['check_effort', '確認の考える長さ'], ['limit', '出力の上限'], ['temperature', 'ばらつき'], ['check_temperature', '読み取りと確認のばらつき']];
function run(r) {
  const t = r.settings, going = r.state === 'running';
  return el('li', {class: 'told'}, el('p', {}, el('b', {}, `${clock(r.at)}　${t.model}`), t.check_model && t.check_model !== t.model && `　確認 ${t.check_model}`, `　訂正事例 ${r.cases ? 'あり' : 'なし'}`),
    SET.some(([k]) => t[k]) && el('p', {class: 'muted'}, SET.filter(([k]) => t[k]).map(([k, name]) => `${name} ${t[k]}`).join('　')),
    going && el('p', {class: 'working', role: 'status'}, `${r.rows.length + r.todo.length}件中${r.rows.length}件が終わりました`), r.state === 'stopped' && el('p', {class: 'muted'}, r.why || '途中で止めました。'),
    r.rows.length > 0 && el('details', {}, el('summary', {}, '問題ごとの結果'), el('ul', {class: 'stack'}, r.rows.map(lines))),
    el('div', {class: 'row'}, going ? button('止める', go(`measure/${r.id}/stop`)) : button('結果を消す', event => confirm('この試験の結果を消しますか。元に戻せません。') && go(`measure/${r.id}/delete`)(event))));
}

// The runs under each other, so that they can be compared.
const HEADS = ['試験', '解説を作れた', '解説のない図と項目', '誤って書いた文', '書き漏らし', '入れた誤りの発見', 'そのほかの指摘', '1件の時間'];
function compared(runs) {
  const cells = r => [`${clock(r.at)} ${r.settings.model}（事例${r.cases ? 'あり' : 'なし'}）`, `${r.sum.written}/${r.sum.of}件`, r.sum.bare, r.sum.cut, r.sum.added, `${r.sum.found}/${r.sum.planted}`, r.sum.other, `${r.sum.seconds}秒`];
  return el('div', {class: 'scroll'}, el('table', {}, el('thead', {}, el('tr', {}, HEADS.map(h => el('th', {scope: 'col'}, h)))), el('tbody', {}, runs.map(r => el('tr', {}, cells(r).map(v => el('td', {}, String(v))))))));
}

export function measured(data) {
  clearTimeout(timer);
  names = Object.fromEntries(data.problems.map(p => [p.id, p]));
  const going = data.runs.some(r => r.state === 'running');
  part.replaceChildren(el('div', {class: 'stack'}, el('h3', {}, '問題集と試験'),
    el('p', {class: 'muted'}, '練習用の資料の図とデータを問題集として残し、部内の生成AIに毎回書かせて、プログラムが誤りを数えます。モデル、設定、訂正事例を変える前と後で比べます。プログラムが照合できない、図の読み違いや説明の筋の誤りは数えません。同じ設定でも結果は揺れます。'),
    el('details', {}, el('summary', {}, `問題集（${data.problems.length}件）`), el('ul', {class: 'stack'}, data.problems.map(p => el('li', {}, flight(p.id), p.weather.length > 0 && `　${p.weather.join('・')}　`, !going && button('消す', event => confirm('この問題を消しますか。元に戻せません。') && go(`measure/problem/${p.id}/delete`)(event)))))),
    data.problems.length > 0 && !going && el('div', {class: 'row'}, button('訂正事例なしで試験する', go('measure')), button('訂正事例ありで試験する', go('measure', {cases: true}))),
    data.problems.length > 0 && !going && el('p', {class: 'muted'}, '1件に数分から十数分かかります。資料を作る人がいれば、そちらを先にします。'), said,
    data.runs.some(r => r.rows.length) && compared(data.runs.filter(r => r.rows.length)),
    data.runs.length > 0 && el('ul', {class: 'stack'}, data.runs.map(run))));
  if (going) timer = setTimeout(() => { if (!part.querySelector('details[open]')) measure(); else timer = setTimeout(measure, 30000); }, 10000);
}
