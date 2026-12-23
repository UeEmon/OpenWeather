import {$, el, api, local, failure} from './common.js';

const STATES = {pending: '承認待ち', active: '利用中', stopped: '停止中'};
const account = $('#account'), box = $('#users');

function mine(user) {
  const said = el('div', {'aria-live': 'polite'});
  const word = (label, name, props) => el('label', {}, label, el('input', {type: 'password', name, required: true, maxlength: '200', ...props}));
  account.replaceChildren(el('p', {}, el('b', {}, user.name), user.role === 'admin' && '　管理者'),
    el('details', {}, el('summary', {}, 'パスワードを変える'), el('form', {class: 'stack', onsubmit: async event => {
      event.preventDefault();
      const form = event.target;
      try {
        await api('password', Object.fromEntries(new FormData(form)));
        form.reset();
        said.replaceChildren(el('p', {role: 'status'}, '変更しました。ほかの端末ではログアウトしました。'));
      } catch (error) { said.replaceChildren(failure(error)); }
    }}, el('input', {type: 'text', autocomplete: 'username', value: user.name, hidden: true}), word('今のパスワード', 'current', {autocomplete: 'current-password'}),
    word('新しいパスワード（10文字以上）', 'password', {autocomplete: 'new-password', minlength: '10'}), el('button', {class: 'button'}, '変更する'), said)),
    el('button', {class: 'button plain', onclick: async () => { await api('logout', {}); location.href = '/login'; }}, 'ログアウト'));
}

function people(data, me) {
  const said = el('div', {'aria-live': 'polite'});
  const send = async (path, body, question) => {
    if (question && !confirm(question)) return people(data, me);
    try { people(await api(path, body), me); } catch (error) { people(data, me); $('#users-said').replaceChildren(failure(error)); }
  };
  const act = (text, u, state, question, main) => el('button', {class: 'button' + (main ? ' main' : ' plain'), onclick: () => send('users/' + u.id, {state}, question)}, text);
  const row = u => el('li', {class: 'person'}, el('div', {}, el('b', {}, u.email), el('div', {class: 'muted'}, `${STATES[u.state]}　${u.seen ? '最後の利用 ' + local(u.seen * 1000) : '登録 ' + local(u.created * 1000)}`)),
    u.id === me.id ? el('span', {class: 'muted'}, '自分（管理者）') : el('div', {class: 'row'},
      u.state === 'pending' && [act('承認する', u, 'active', null, true), act('断る', u, 'refused', `${u.email} の登録を断って消しますか。`)],
      u.state === 'active' && [el('select', {'aria-label': `${u.email}の役割`, onchange: e => send('users/' + u.id, {role: e.target.value}, `${u.email} を「${data.roles[e.target.value]}」にしますか。`)},
        Object.entries(data.roles).map(([k, name]) => el('option', {value: k, selected: k === u.role}, name))), act('停止する', u, 'stopped', `${u.email} を停止しますか。すぐにログアウトされます。`)],
      u.state === 'stopped' && act('再開する', u, 'active')));
  const mail = data.mail;
  box.replaceChildren(
    !mail.ready && el('p', {class: 'error'}, 'メールの送信が未設定のため、新しい登録とパスワードの決め直しは止まっています。サーバーの設定（CAVOK_SMTP_URL など）が必要です。') || '',
    mail.error ? el('p', {class: 'error'}, `最後のメールを送れませんでした（${mail.error}、${local(mail.at * 1000)}）。`) : '',
    el('label', {class: 'check'}, el('input', {type: 'checkbox', checked: data.approval, onchange: e => send('users', {approval: e.target.checked},
      e.target.checked ? null : '承認をなくすと、メールを受け取れる人は誰でも、登録してすぐにCAVOKを使えます。よろしいですか。')}), '登録した人は、管理者が承認してから使える'),
    el('ul', {}, data.users.map(row)), said);
  said.id = 'users-said';
}

api('me').then(async ({user}) => {
  if (!user) return;
  mine(user);
  $('#people').hidden = user.role !== 'admin';
  if (user.role === 'admin') people(await api('users'), user);
}).catch(error => account.replaceChildren(failure(error)));
