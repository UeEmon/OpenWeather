// The switch between the companies' AIs and the organisation's own, for the administrator of the edition on the premises.
import {$, el, api, enter, failure} from './common.js';

const NOTES = {inhouse: '飛行計画と気象の資料を、外部の生成AIに送りません。部内の生成AIが止まったときも、外部には切り替えず、図・電文・規則による注意点だけの資料を作ります。',
  both: '利用者が、資料を作るたびに選びます。部内で作った資料は、確認・動画の音声・質問への回答も部内で行います。',
  external: '部内の生成AIを使いません。部内の生成AIで作る予定だった飛行予定は、AIの解説なしの資料になります。'};

function show(ai, message) {
  const said = el('div', {'aria-live': 'polite'}, message || ''), note = el('p', {class: 'muted'}), key = el('input', {type: 'password', name: 'key', autocomplete: 'off', placeholder: ai.key.set ? '変更するときだけ入れる' : 'サーバーが求めるときだけ'});
  const field = (label, name, hint, required) => el('label', {}, label, el('input', {type: 'text', name, value: ai[name], placeholder: hint, maxlength: '500', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', required}));
  const send = async (change, done) => {
    try { show(await api('ai', change), el('p', {role: 'status'}, done)); } catch (error) { said.replaceChildren(failure(error)); }
  };
  const form = el('form', {class: 'stack', onsubmit: event => {
    event.preventDefault();
    const {key: typed, ...rest} = Object.fromEntries(new FormData(form));
    send({...rest, ...(typed && {key: typed})}, '保存しました。次に作る資料から使います。');
  }},
  el('fieldset', {class: 'choice wide modes'}, el('legend', {}, '使う生成AI'), Object.entries(ai.modes).map(([value, name]) => el('label', {}, el('input', {type: 'radio', name: 'mode', value, checked: value === ai.mode}), name))), note,
  el('h3', {}, '部内の生成AIのサーバー'), el('p', {class: 'muted'}, 'OpenAI互換のAPIを持つサーバー（vLLM、Ollamaなど）につなぎます。気象図を読めるモデルが要ります。'),
  field('アドレス', 'url', 'http://ai-server:8000/v1'), el('div', {class: 'fields'}, field('解説を書くモデル', 'model', 'サーバーでのモデルの名前'), field('事実を確認するモデル（空なら同じ）', 'check_model', '')),
  el('details', {open: Boolean(ai.effort || ai.check_effort || ai.limit || ai.temperature || ai.check_temperature)}, el('summary', {}, '考える長さ、出力の上限、答えのばらつき'), el('div', {class: 'stack'}, el('div', {class: 'fields'},
    ...[['effort', '解説を書くときの考える長さ'], ['check_effort', '事実を確認するときの考える長さ']].map(([key, label]) => el('label', {}, label, el('select', {name: key}, Object.entries(ai.efforts).map(([value, name]) => el('option', {value, selected: value === ai[key]}, name))))),
    el('label', {}, '1回の出力の上限（トークン）', el('input', {type: 'number', name: 'limit', min: '1000', max: '999999', value: ai.limit, placeholder: '空ならサーバーに任せる'})),
    ...[['temperature', '解説を書くときのばらつき（temperature）'], ['check_temperature', '図の読み取りと事実の確認のばらつき']].map(([key, label]) => el('label', {}, label, el('input', {type: 'number', name: key, min: '0', max: '2', step: '0.01', value: ai[key], placeholder: '空ならサーバーに任せる'})))),
    el('p', {class: 'muted'}, '上限は、考察を含めて32,000くらいが目安です。答えが上限で切れたときは、1回だけ頼み直します。考える長さの指定を断るサーバーもあります。ばらつきは0に近いほど、毎回同じ答えに近づきます。変えたときは、「不具合・要望」の「問題集と試験」で前と比べてください。'))),
  el('label', {}, `サーバーのキー　${ai.key.set ? `設定済み ${ai.key.hint}` : '未設定'}`, key),
  el('div', {class: 'row'}, el('button', {class: 'button main'}, '保存する'), el('button', {type: 'button', class: 'button', onclick: event => attempt(event.target, said)}, '確かめる'),
    ai.key.set && el('button', {type: 'button', class: 'button plain', onclick: () => confirm('サーバーのキーを消しますか。') && send({key: ''}, 'キーを消しました。')}, 'キーを消す')),
  el('p', {class: 'muted'}, '「確かめる」は、保存した設定で、つながるか、図を読めるか、資料1件分の長さを読めるかを試します。サーバーによっては数分以上かかります。飛行の情報は送りません。'), said);
  const explain = () => { note.textContent = NOTES[form.elements.mode.value]; };
  form.addEventListener('change', explain);
  $('#inhouse').replaceChildren(form);
  explain();
  $('#closed').hidden = ai.mode !== 'inhouse';
}

async function attempt(button, said) {
  const list = el('ul', {class: 'stack'}), working = el('p', {class: 'working'}, '確かめています');
  button.disabled = true;
  said.replaceChildren(list, working);
  try {
    const response = await fetch('/api/ai/try', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'});
    if (response.status === 401) enter();
    if (!response.ok) throw Error((await response.json()).error);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let rest = '', good = true;
    for (;;) {
      const {done, value} = await reader.read();
      if (done) break;
      const lines = (rest + value).split('\n');
      rest = lines.pop();
      for (const line of lines) {
        const {name, ok, told} = JSON.parse(line);
        good &&= ok;
        list.append(el('li', {}, el('span', {class: 'level ' + (ok ? 'info' : 'warning')}, ok ? 'よし' : '問題あり'), el('b', {}, name), `　${told}`));
      }
    }
    working.replaceWith(el('p', {role: 'status'}, good ? '資料作りに使えます。解説の正しさは、できた資料で確かめてください。' : 'このままでは資料作りに使えません。'));
  } catch (error) { working.replaceWith(failure(error)); }
  button.disabled = false;
}

api('me').then(async ({user, edition}) => {
  if (edition.name !== 'onprem') return;
  const ai = await api('ai');
  $('#closed').hidden = ai.mode !== 'inhouse';
  if (user?.role !== 'admin') return;
  $('#switch').hidden = false;
  show(ai);
}).catch(error => { $('#switch').hidden = false; $('#inhouse').replaceChildren(failure(error)); });
