import {$, el, api, about, link, failure} from './common.js';

// The guide to an AI key: choose an AI, make its key and paste it, done. The address keeps the step (#gemini), because
// a phone may load this screen again after the visit to the AI's own site.
const box = $('#box');
// What the companies' screens looked like in December 2026.
// trait: only what is known, no overall advice. The errors found: 33 of 38 by ChatGPT, 25 by Gemini, Claude not measured (README, trial.py).
const AIS = {
  gemini: {company: 'Google', trait: '費用が最も安い', keys: 'https://aistudio.google.com/apikey', make: 'キーを作るボタン（Create API key）を押し、できたキーをコピーします。',
    before: 'Googleアカウントでログインし、利用規約に同意します。',
    pay: '無料枠のままでも試せますが、使える回数が少なく、送った内容（飛行計画を含む）をGoogleが製品の改善に使います。使わせたくないときは、同じ画面の「Set up billing」（支払いの設定）で有料枠にします。前払いで、最低額はふつう5ドルです。'},
  openai: {company: 'OpenAI', trait: '誤りを見つける力が高い', keys: 'https://platform.openai.com/api-keys', make: '「Create new secret key」を押し、権限（Permissions）を選ぶ欄があれば「All」にして作り、キーをコピーします。',
    before: 'OpenAIのアカウントでログインします。', bill: 'https://platform.openai.com/settings/organization/billing/overview',
    pay: 'ChatGPTの有料プランとは別に、APIの料金を前払いします。最低額は5ドルです。残高がないと、キーがあっても動きません。'},
  claude: {company: 'Anthropic', trait: '解説の既定のAI', keys: 'https://platform.claude.com/settings/keys', make: '「Create Key」を押し、名前（例 CAVOK）を付けて作り、キーをコピーします。',
    before: 'Claude Consoleにログインします。', bill: 'https://platform.claude.com/settings/billing',
    pay: 'Claudeの有料プランとは別に、APIの料金を前払いします（「Buy credits」）。残高がないと、キーがあっても動きません。'},
};
const STEPS = ['AIを選ぶ', 'キーを登録する', '完了'];
let known;

function show(step, title, ...rest) {
  box.replaceChildren(el('ol', {class: 'progress', 'aria-label': '登録の段階'}, STEPS.map((name, i) => el('li', {'aria-current': i === step ? 'step' : null}, name))),
    el('h1', {tabindex: '-1'}, title), ...rest.flat().filter(Boolean));
  document.title = `${title} | CAVOK`;
  scrollTo(0, 0);
  $('h1', box).focus({preventScroll: true});
}

async function leave() {
  try { await api('welcome', {}); location.href = '/'; }
  catch (error) { box.append(failure(error)); }
}
const later = () => el('button', {type: 'button', class: 'button plain', onclick: leave}, 'あとで登録する');
const any = () => Object.values(known.keys).some(k => k.set);

function abilities(name) {
  const until = known.until[name];
  if (!known.speaks.includes(name)) return '資料の解説・質問への回答・事実の確認。動画は字幕だけになります';
  return '資料の解説・質問への回答・事実の確認・動画の音声' + (until ? `（音声は${until.replaceAll('-', '/')}に提供が終わります）` : '');
}

function choose() {
  show(0, 'AIのAPIキーを登録する',
    el('p', {}, 'キーを登録すると、AIが天気図を読んで資料に解説を付け、質問に答えます。1社分で始められます。'),
    el('div', {class: 'ais'}, Object.entries(AIS).map(([name, ai]) => {
      const k = known.keys[name], cost = known.cost[name];
      return el('a', {class: 'route', href: '#' + name}, el('b', {}, `${k.label}（${ai.company}）`, el('span', {class: 'level info'}, ai.trait), k.set && el('span', {class: 'level info'}, `登録済み ${k.hint}`)),
        el('span', {}, abilities(name)), cost && el('span', {class: 'muted'}, `資料1件 ${about(cost)}（このAIだけで作る場合の目安）`));
    })),
    el('p', {class: 'muted'}, '料金は、選んだAIの会社から自分に請求されます。2社分を登録すると、解説を書いたAIとは別のAIが事実を確認します。'),
    el('p', {class: 'muted'}, '資料にわざと入れた38か所の誤りを確認させた比較（2026年12月）では、ChatGPTが33か所、Geminiが25か所を見つけました。Claudeは比べていません。'),
    el('p', {class: 'muted'}, 'キーがなくても、気象図・電文・規則による注意点の資料は作れます。'),
    any() ? el('a', {class: 'button plain', href: '/'}, 'ブリーフィングの画面へ') : later());
}

function enter(name) {
  const ai = AIS[name], {label, set, hint} = known.keys[name], said = el('div', {'aria-live': 'polite'});
  const button = el('button', {class: 'button main'}, '確かめて登録する');
  const input = el('input', {type: 'password', name: 'key', required: true, autocomplete: 'off', autocapitalize: 'off', spellcheck: 'false', maxlength: '300'});
  const seen = el('input', {type: 'checkbox', onchange: () => { input.type = seen.checked ? 'text' : 'password'; }});
  show(1, `${label}のキーを登録する`,
    el('ol', {class: 'how'},
      el('li', {}, link(ai.keys, `${label}のキーを作る画面を開く`), el('div', {}, ai.before)),
      el('li', {}, ai.make, el('div', {class: 'muted'}, 'キーは一度しか表示されないことがあります。コピーするまで画面を閉じないでください。')),
      el('li', {}, ai.pay, ai.bill && el('div', {}, link(ai.bill, '支払いの画面を開く'))),
      el('li', {}, 'この画面に戻り、キーを貼り付けます。')),
    el('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      button.disabled = true;
      said.replaceChildren(el('p', {class: 'working'}, `${label}に確かめています`));
      try {
        const {keys, doubt} = await api('keys/try', {provider: name, key: input.value.trim()});
        known.keys = keys;
        history.replaceState(null, '', '/welcome');  // going back does not ask for the same key again
        done(name, doubt);
      } catch (error) { said.replaceChildren(failure(error)); button.disabled = false; }
    }}, el('label', {}, `${label}のAPIキー`, set && `（登録済み ${hint}。入れると置き換わります）`, input), el('label', {class: 'check'}, seen, 'キーを表示する'), button, said),
    el('p', {class: 'muted'}, 'キーはCAVOKのサーバーに保存し、自分の資料・動画・質問だけに使います。ほかの利用者と管理者の画面には出ません。'),
    el('div', {class: 'row'}, el('a', {class: 'button plain', href: '#'}, 'AIを選び直す'), !any() && later()));
}

function done(name, doubt) {
  const others = Object.keys(AIS).filter(k => !known.keys[k].set), {label, hint} = known.keys[name];
  show(2, `${label}のキーを登録しました`,
    doubt ? el('p', {class: 'notice'}, `キー（${hint}）は保存しましたが、使えるかは確かめられませんでした。${doubt}`)
      : el('p', {}, `${label}がキー（${hint}）を受け付けました。残高は確かめていません。資料を作るときに残高が足りなければ、画面でお知らせします。`),
    el('p', {}, '次に作る資料から、AIの解説が付きます。'),
    el('a', {class: 'button main', href: '/'}, 'ブリーフィングを始める'),
    others.length > 0 && el('p', {class: 'muted'}, 'もう1社を登録すると、別のAIが事実を確認します。', others.map((k, i) => [i ? '、' : '', el('a', {href: '#' + k}, known.keys[k].label)]), 'を登録する'),
    el('p', {class: 'muted'}, 'キーの変更と削除は、', el('a', {href: '/settings'}, '設定'), 'でできます。'));
}

const open = () => { const name = location.hash.slice(1); Object.hasOwn(AIS, name) ? enter(name) : choose(); };
try {
  known = await api('welcome');
  addEventListener('hashchange', open);
  open();
} catch (error) { box.replaceChildren(failure(error)); }
