import {$, el, api, local, link, web, failure, header} from './common.js';

header('/settings');
let admin = false;  // only an administrator changes what is collected
const STATES = {ok: '正常', stale: '古い', failing: '再試行中', missing: '未取得', off: '停止中', on_demand: '資料を作るときに取得', by_file: 'ファイルで入れたもの'};

function keys(status) {
  const form = $('#keys');
  const {openrouter: r, ...own} = status;
  $('#router').replaceChildren(el('p', {}, r.set ? `OpenRouterにつながっています（${r.hint}）。1つの残高で、Claude・ChatGPT・Geminiを使えます。` : 'OpenRouterにつなぐと、キーを貼り付けずに、1つの残高でClaude・ChatGPT・Geminiを使えます。'),
    el('div', {class: 'row'}, el('a', {class: 'button', href: '/welcome#openrouter'}, r.set ? 'つなぎ直す' : 'OpenRouterにつなぐ'), r.set && link('https://openrouter.ai/settings/credits', '残高を見る・入金する'),
      r.set && el('button', {type: 'button', class: 'button plain', onclick: () => confirm('OpenRouterとの接続を切りますか。CAVOKからキーを消します。') && save({openrouter: ''})}, '接続を切る')));
  form.replaceChildren(...Object.entries(own).map(([name, k]) => {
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
  if (s.interval_seconds && !admin) parts.push(el('p', {}, s.enabled ? `${s.interval_seconds / 60}分ごとに集めます。` : '集めていません。'));
  if (s.interval_seconds && admin) {
    const on = el('input', {type: 'checkbox', checked: s.enabled});
    const minutes = el('input', {type: 'number', value: String(s.interval_seconds / 60), min: String(s.min_seconds / 60), max: String(s.max_seconds / 60), style: 'width:6em;margin:0', 'aria-label': `${s.name}の取得間隔（分）`});
    parts.push(el('div', {class: 'row'}, el('label', {class: 'check'}, on, '集める'), minutes, '分ごと', el('button', {class: 'button', onclick: async () => {
      try { sources(await api('sources/' + kind, {enabled: on.checked, interval_seconds: Math.round(+minutes.value) * 60})); } catch (error) { said.replaceChildren(failure(error)); }
    }}, '保存')), said);
  }
  if (s.own_key && admin) {
    const key = el('input', {type: 'password', autocomplete: 'off', placeholder: s.own_key.set ? '変更するときだけ入れる' : '未設定'}), told = el('div', {});
    const send = async value => { try { sources(await api('sources/' + kind, {key: value})); } catch (error) { told.replaceChildren(failure(error)); } };
    parts.push(el('label', {}, `${s.own_key.label}　${s.own_key.set ? `設定済み ${s.own_key.hint}` : '未設定'}`, key), el('p', {class: 'muted'}, s.own_key.note, ' ', link(s.own_key.url, 'キーの申し込み方')),
      el('div', {class: 'row'}, el('button', {type: 'button', class: 'button', onclick: () => key.value.trim() && send(key.value.trim())}, '保存'),
        s.own_key.set && el('button', {type: 'button', class: 'button plain', onclick: () => confirm(`${s.own_key.label}を消しますか。`) && send('')}, '消す')), told);
  }
  parts.push(el('p', {class: 'credit'}, s.attribution, ...(s.terms_urls || []).map((u, i) => [' ', link(u, `利用条件${i + 1}`)])));
  return el('div', {class: 'stack', style: 'border-top:1px solid var(--line);padding-top:14px'}, parts);
}
const sources = status => $('#sources').replaceChildren(...Object.entries(status).map(([k, s]) => source(k, s)));

// Files saved on the SWIM screens, sent together because the airways come as four files.
const form = $('#swim');
form.addEventListener('submit', async event => {
  event.preventDefault();
  const files = [...form.elements.file.files], said = $('#swim-said'), button = $('button', form);
  if (!files.length) return;
  button.disabled = true;
  said.replaceChildren(el('p', {class: 'working'}, '読み取っています'));
  try {
    const response = await fetch('/api/swim', {method: 'POST', headers: {'Content-Type': 'application/octet-stream', 'X-Files': encodeURIComponent(JSON.stringify(files.map(f => [f.name, f.size, f.lastModified])))}, body: new Blob(files)});
    const data = await response.json();
    if (!response.ok) throw Error(data.error);
    form.reset();
    said.replaceChildren(el('div', {class: 'stack', role: 'status'}, data.told.map(t => el('p', {}, t))));
    sources(data.sources);
    held(data.airways);
  } catch (error) { said.replaceChildren(failure(error)); }
  button.disabled = false;
});
const held = a => $('#cycle').replaceChildren(`今の航空路データ: ${a.from}から有効（次の版は${a.until}から）`);
api('airways').then(held, () => {});

api('me').then(async ({user, sponsor}) => {
  if (web(sponsor)) { $('#sponsor').append(link(sponsor, 'GitHub Sponsorsで寄付する')); $('#support').hidden = false; }
  admin = user?.role === 'admin';
  api('keys').then(keys, error => $('#keys').replaceChildren(failure(error)));
  sources(await api('sources'));
}).catch(error => $('#sources').replaceChildren(failure(error)));
