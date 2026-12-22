import {$, el, api, local, link, failure, header} from './common.js';

header('/settings');
const STATES = {ok: '正常', stale: '古い', failing: '再試行中', missing: '未取得', off: '停止中', on_demand: '資料を作るときに取得'};

function keys(status) {
  const form = $('#keys');
  form.replaceChildren(...Object.entries(status).map(([name, k]) => {
    const input = el('input', {type: 'password', name, autocomplete: 'off', placeholder: k.set ? '変更するときだけ入れる' : '未設定'});
    const send = value => save({[name]: value});
    return el('div', {}, el('label', {}, `${k.label}　${k.set ? `設定済み ${k.hint}` : '未設定'}`, input),
      el('div', {class: 'row', style: 'margin-top:8px'}, el('button', {type: 'button', class: 'button', onclick: () => input.value.trim() && send(input.value.trim())}, '保存'),
        k.source === 'screen' && el('button', {type: 'button', class: 'button plain', onclick: () => confirm(`${k.label}のキーを消しますか。`) && send('')}, '消す')));
  }), el('div', {id: 'said'}));
}

async function save(change) {
  try { keys(await api('keys', change)); $('#said').replaceChildren(el('p', {role: 'status'}, '保存しました。')); }
  catch (error) { $('#said').replaceChildren(failure(error)); }
}

function source(kind, s) {
  const said = el('div', {});
  const parts = [el('h3', {}, s.name), el('p', {}, `${STATES[s.state] || s.state}`, s.fetched_at && `　最後の取得 ${local(s.fetched_at)}`, s.error && `　エラー ${s.error}`)];
  if (s.state !== 'on_demand') {
    const on = el('input', {type: 'checkbox', checked: s.enabled});
    const minutes = el('input', {type: 'number', value: String(s.interval_seconds / 60), min: String(s.min_seconds / 60), max: String(s.max_seconds / 60), style: 'width:6em;margin:0', 'aria-label': `${s.name}の取得間隔（分）`});
    parts.push(el('div', {class: 'row'}, el('label', {class: 'check'}, on, '集める'), minutes, '分ごと', el('button', {class: 'button', onclick: async () => {
      try { sources(await api('sources/' + kind, {enabled: on.checked, interval_seconds: Math.round(+minutes.value) * 60})); } catch (error) { said.replaceChildren(failure(error)); }
    }}, '保存')), said);
  }
  parts.push(el('p', {class: 'credit'}, s.attribution, ...(s.terms_urls || []).map((u, i) => [' ', link(u, `利用条件${i + 1}`)])));
  return el('div', {class: 'stack', style: 'border-top:1px solid var(--line);padding-top:14px'}, parts);
}
const sources = status => $('#sources').replaceChildren(...Object.entries(status).map(([k, s]) => source(k, s)));

api('keys').then(keys, error => $('#keys').replaceChildren(failure(error)));
api('sources').then(sources, error => $('#sources').replaceChildren(failure(error)));
