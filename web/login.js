import {$, el, failure, outside} from './common.js';

const box = $('#box');
box.after(outside());
const field = (label, props, hint) => el('label', {}, label, el('input', {required: true, ...props}), hint && el('span', {class: 'muted'}, hint));
const email = () => field('メールアドレス', {type: 'email', name: 'email', autocomplete: 'username', maxlength: '254', inputmode: 'email'});
let onprem = false;  // where a number or a name will do as well
const who = () => onprem ? field('ID（職員番号など）かメールアドレス', {type: 'text', name: 'email', autocomplete: 'username', maxlength: '254', autocapitalize: 'none', spellcheck: 'false'}) : email();
const fresh = () => field('パスワード', {type: 'password', name: 'password', autocomplete: 'new-password', minlength: '10', maxlength: '200'}, '10文字以上');
const show = (title, ...rest) => { box.replaceChildren(el('h1', {}, title), ...rest.filter(Boolean)); document.title = `${title} | CAVOK`; };
const other = (text, open) => el('button', {type: 'button', class: 'button plain', onclick: open}, text);

async function post(path, body) {
  const response = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(Error(data.error || `通信できませんでした（${response.status}）。`), {status: response.status});
  return data;
}

function enter() {  // only to a screen of this site
  const to = new URL(new URLSearchParams(location.search).get('next') || '/', location.origin);
  location.replace(to.origin === location.origin && !/^\/(login|setup)/.test(to.pathname) ? to.pathname + to.search : '/');
}

function form(fields, action, working, send) {
  const said = el('div', {'aria-live': 'polite'}), button = el('button', {class: 'button main'}, action);
  return el('form', {class: 'stack', onsubmit: async event => {
    event.preventDefault();
    button.disabled = true;
    said.replaceChildren(el('p', {class: 'working'}, working));
    try { await send(Object.fromEntries(new FormData(event.target))); }
    catch (error) { said.replaceChildren(failure(error)); button.disabled = false; }
  }}, fields, button, said);
}

// A small calculation that is nothing for a person and dear for a bot that signs up by the thousand.
async function puzzle() {
  const started = Date.now(), {challenge, bits, wait} = await (await fetch('/api/puzzle')).json(), encoder = new TextEncoder();
  for (let n = 0; ; n += 512) {
    const hashes = await Promise.all(Array.from({length: 512}, (_, i) => crypto.subtle.digest('SHA-256', encoder.encode(`${challenge}:${n + i}`))));
    const i = hashes.findIndex(h => new DataView(h).getUint32(0) >>> (32 - bits) === 0);
    if (i < 0) continue;
    await new Promise(done => setTimeout(done, Math.max(0, started + wait * 1000 - Date.now())));
    return {challenge, answer: String(n + i)};
  }
}

function byMail(kind, title, text, action) {
  // Not for people: it is out of sight, and a bot that fills in every field gives itself away.
  const trap = el('div', {class: 'trap', 'aria-hidden': 'true'}, el('label', {}, 'website', el('input', {type: 'text', name: 'website', tabindex: '-1', autocomplete: 'off'})));
  show(title, el('p', {}, text), form([email(), trap], action, '確認して送っています', async data => {
    await post('/api/' + kind, {...data, ...await puzzle()});
    show('メールを確認してください', el('p', {}, `${data.email} にメールを送りました。中のリンクを開いて、パスワードを決めてください。`),
      el('p', {class: 'muted'}, '届かないときは、迷惑メールの中と、アドレスの間違いを確かめてください。'), other('ログインに戻る', login));
  }), other('ログインに戻る', login));
}

let mail = false, directory = false, sso = '';
// The browser proves the sign-in of the computer by itself; the server only has to ask for it.
// quiet: nobody has pressed anything, so a browser without a ticket is no failure.
async function single(quiet) {
  show('ログイン', el('p', {class: 'working'}, 'パソコンのサインインを確かめています'));
  try { await post('/api/sso', {}); enter(); }
  catch (error) { login(quiet === true && error.status === 401 ? null : failure(error)); }
}

function login(said) {
  show('ログイン', said instanceof Node && said, sso && el('div', {class: 'stack'}, el('button', {type: 'button', class: 'button', onclick: single}, 'パソコンのサインインで入る'), el('p', {class: 'muted'}, 'パスワードを入れずに、職員アカウントで入ります。')), form([who(), field('パスワード', {type: 'password', name: 'password', autocomplete: 'current-password', maxlength: '200'})], 'ログイン', '確かめています',
    async data => { await post('/api/login', data); enter(); }),
  directory && el('p', {class: 'muted'}, '職員アカウントのIDとパスワードで入れます。はじめての方も、そのまま入ってください。'),
  mail ? el('div', {class: 'row'},
    other('新しく登録する', () => byMail('register', '新しく登録する', 'メールアドレスに、登録を続けるためのリンクを送ります。アドレスは、ログインと連絡だけに使います。', '確認メールを送る')),
    other('パスワードを忘れた', () => byMail('reset', 'パスワードを決め直す', '登録したメールアドレスに、新しいパスワードを決めるリンクを送ります。', 'メールを送る')))
    : el('p', {class: 'muted'}, onprem ? directory ? 'CAVOKのパスワードを忘れた方は、管理者からリンクを受け取ってください。' : 'はじめての方と、パスワードを忘れた方は、管理者からリンクを受け取ってください。' : 'いまは新しい登録を受け付けていません。'));
}

function finish(kind, token) {
  const first = ['register', 'invite'].includes(kind);
  show(first ? 'パスワードを決める' : '新しいパスワードを決める', form([fresh()], first ? '登録する' : '変更する', '保存しています', async data => {
    const {state} = await post('/api/finish', {...data, token});
    if (state === 'ok') return enter();
    show(kind === 'register' ? '登録しました' : 'パスワードを変更しました', el('p', {}, '管理者が承認すると使えるようになります。承認されたら、メールでお知らせします。'),
      kind === 'register' && el('p', {class: 'muted'}, '最初のログインのあとに、AIを使うための設定を案内します。'), other('ログインに戻る', login));
  }), other('ログインに戻る', login));
}

async function start() {
  const me = await (await fetch('/api/me')).json(), link = /^#(register|reset|invite|renew)=([\w-]+)$/.exec(location.hash);
  mail = me.mail;
  directory = me.directory;
  sso = me.sso;
  onprem = me.edition.name === 'onprem';
  if (link) {
    history.replaceState(null, '', '/login');  // the secret does not stay in the address bar
    return finish(link[1], link[2]);
  }
  if (me.state === 'ok') return enter();
  if (me.state === 'login') return sso === 'auto' && !new URLSearchParams(location.search).has('out') ? single(true) : login();  // who has just logged out stays out
  if (location.pathname !== '/setup') return location.replace('/setup');
  show('最初の管理者を登録する', el('p', {}, 'まだ利用者がいません。ここで登録した人が、ほかの利用者の承認と停止を行います。'),
    form([who(), fresh()], '登録する', '保存しています', async data => { await post('/setup', data); enter(); }));
}
addEventListener('hashchange', start);
start().catch(error => show('CAVOK', failure(error)));
