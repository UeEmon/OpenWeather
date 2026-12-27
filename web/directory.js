// How people come in on the premises: the ways that the administrator switches, the settings of the directory, and the key for single sign-on.
import {$, el, api, failure} from './common.js';

const NOTES = {by_link: 'メールもほかの仕組みも要りません。職員番号などのIDで登録できます。', by_mail: '本人がメールアドレスで登録します。部内のメールサーバーと、HTTPSでの接続が要ります。',
  by_directory: '本人が、いつものIDとパスワードで入ります。名簿で止めた人は、1時間以内に使えなくなります。',
  by_sso: 'パソコンでドメインにサインインしていれば、IDもパスワードも入れずに職員アカウントで入れます。', sso_auto: '切ると、ログイン画面のボタンを押したときだけ試します。ドメインに参加していない端末が多く、開くたびにサインインの窓が出るときは切ります。'};
let drawn = false;

/* data: the overview of the people. turn(change): switches and resolves when it is done; again(): reads the people once more. */
export function ways(data, turn, again) {
  $('#ways').hidden = false;
  if (!drawn) {
    drawn = true;
    $('#entry').replaceChildren(el('div', {id: 'way-list', class: 'stack'}), el('div', {id: 'way-said', 'aria-live': 'polite'}), el('details', {id: 'directory'}, el('summary', {}, '職員アカウントの名簿につなぐ'), el('div', {class: 'stack'})),
      el('details', {id: 'sso'}, el('summary', {}, 'SSOの鍵（keytab）を入れる'), el('div', {class: 'stack'})));
    key(data.sso, again);
    api('directory').then(d => form(d, again), error => $('#directory .stack').replaceChildren(failure(error)));
  }
  const staff = data.directory && data.ways.by_directory.on, single = staff && data.sso.ready;
  const need = {by_mail: !data.mail.ready && 'メールの送信が未設定です。サーバーの設定（CAVOK_SMTP_URL など）が要ります。', by_directory: !data.directory && '下の「職員アカウントの名簿につなぐ」で、先に設定します。',
    by_sso: !staff ? '先に「職員アカウント（名簿）で入る」を使えるようにします。' : !data.sso.ready && '下の「SSOの鍵（keytab）を入れる」で、先に設定します。', sso_auto: !(single && data.ways.by_sso.on) && 'SSOを使うときに選べます。'};
  $('#way-list').replaceChildren(el('p', {}, '使う方法を選びます。いくつでも同時に使えます。止めた方法で前に登録した人も、CAVOKのパスワードがあれば入れます。'), ...Object.entries(data.ways).map(([name, way]) =>
    el('div', {}, el('label', {class: 'check'}, el('input', {type: 'checkbox', checked: way.on && !need[name], disabled: Boolean(need[name]), onchange: async event => {
      const box = event.target;
      if (name === 'by_directory' && !box.checked && !confirm('職員アカウントで入っている人は、すぐに使えなくなります。その人の飛行予定も止まります。よろしいですか。')) { box.checked = true; return; }
      box.disabled = true;
      try { $('#way-said').replaceChildren(); await turn({[name]: box.checked}); }
      catch (error) { box.checked = !box.checked; box.disabled = false; $('#way-said').replaceChildren(failure(error)); }
    }}), way.label), el('p', {class: 'muted'}, need[name] || NOTES[name]))));
}

function form(d, again, message) {
  const said = el('div', {'aria-live': 'polite'}, message || '');
  const field = (label, name, hint, more) => el('label', {}, label, el('input', {type: 'text', name, value: d[name], placeholder: hint, maxlength: '500', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', ...more}));
  const kind = el('select', {name: 'kind'}, Object.entries(d.kinds).map(([value, name]) => el('option', {value, selected: value === d.kind}, name)));
  const who = el('input', {type: 'text', maxlength: '254', autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', 'aria-label': '確かめる人のID', placeholder: '確かめる人のID', style: 'flex:1 1 10em;width:auto;margin:0'});
  const attempt = el('button', {type: 'button', class: 'button', onclick: async () => {
    if (!who.value.trim()) return who.focus();
    attempt.disabled = true;
    said.replaceChildren(el('p', {class: 'working'}, '名簿に確かめています'));
    try { const {ok, told} = await api('directory/try', {email: who.value}); said.replaceChildren(el('p', {class: ok ? null : 'error', role: 'status'}, told)); }
    catch (error) { said.replaceChildren(failure(error)); }
    attempt.disabled = false;
  }}, '確かめる');
  $('#directory .stack').replaceChildren(el('form', {class: 'stack', onsubmit: async event => {
    event.preventDefault();
    const {password, ...rest} = Object.fromEntries(new FormData(event.target));
    try { form(await api('directory', {...rest, ...(password && {password})}), again, el('p', {role: 'status'}, '保存しました。「確かめる」で試してから、上で使えるようにしてください。')); again(); }
    catch (error) { said.replaceChildren(failure(error)); }
  }}, el('label', {}, '名簿の種類', kind), field('サーバー', 'url', 'ldaps://ad.example.local', {required: true}), field('探す場所（DN）', 'base', 'DC=example,DC=local', {required: true}),
  field('使える人のグループ（DN。空なら名簿の全員）', 'group', 'CN=CAVOK,OU=Groups,DC=example,DC=local'),
  el('div', {class: 'fields'}, field('読み取り用のアカウント', 'reader', 'cavok-read@example.local'), el('label', {}, `そのパスワード　${d.password ? '設定済み' : '未設定'}`, el('input', {type: 'password', name: 'password', autocomplete: 'off', maxlength: '500', placeholder: d.password ? '変更するときだけ入れる' : ''}))),
  el('label', {}, '部内の認証局の証明書（PEM。公的な証明書なら空）', el('textarea', {name: 'ca', rows: '3', spellcheck: 'false', placeholder: '-----BEGIN CERTIFICATE-----'}, d.ca)),
  el('p', {class: 'muted'}, '通信は必ず暗号化します（ldaps、またはldapのStartTLS）。読み取り用のアカウントには、名簿を読む権限だけを付けてください。本人のパスワードは、CAVOKには保存しません。'),
  el('div', {class: 'row'}, el('button', {class: 'button main'}, '保存する')), el('div', {class: 'row'}, who, attempt), said));
}

/* The key that the administrator of the domain has made for this server. */
function key(d, again, message) {
  const said = el('div', {'aria-live': 'polite'}, message || '');
  const send = async (keytab, told) => {
    try { key(await api('directory/sso', {keytab}), again, el('p', {role: 'status'}, told)); again(); }
    catch (error) { said.replaceChildren(failure(error)); }
  };
  const attempt = el('button', {type: 'button', class: 'button', onclick: async () => {
    attempt.disabled = true;
    said.replaceChildren(el('p', {class: 'working'}, 'このパソコンのサインインを確かめています'));
    try {  // not api(): here a 401 is about the ticket and not about the login
      const response = await fetch('/api/directory/sso/try', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}), told = await response.json();
      if (response.status === 401) throw Error('このブラウザは、サインインを送りませんでした。パソコンがドメインに参加しているか、CAVOKのアドレスをブラウザの許可（イントラネット ゾーンなど）に入れたかを確かめてください。');
      if (!response.ok) throw Error(told.error);
      said.replaceChildren(el('p', {class: told.ok ? null : 'error', role: 'status'}, told.told));
    } catch (error) { said.replaceChildren(failure(error)); }
    attempt.disabled = false;
  }}, 'このパソコンで確かめる');
  $('#sso .stack').replaceChildren(...[el('p', {}, d.name ? `入れてある鍵　${d.name}（${d.realm}）` : '鍵は、まだありません。'),
    !d.able && el('p', {class: 'error'}, 'サーバーに、SSOに要る部品（gssapi）がありません。'),
    el('label', {}, d.name ? '鍵を入れ替える' : '鍵のファイル', el('input', {type: 'file', onchange: async event => {
      const [file] = event.target.files;
      if (!file) return;
      if (file.size > 20000) return said.replaceChildren(failure(Error('keytabのファイルにしては大きすぎます。')));
      await send(btoa(String.fromCharCode(...new Uint8Array(await file.arrayBuffer()))), '鍵を入れました。「このパソコンで確かめる」で試してから、上で使えるようにしてください。');
    }})),
    el('p', {class: 'muted'}, 'ドメインの管理者が、CAVOKを開くときのサーバー名で作ります（ktpass）。作り方とブラウザの設定は、READMEの「シングルサインオン」にあります。鍵は画面には出しません。'),
    d.name && el('div', {class: 'row'}, attempt, el('button', {type: 'button', class: 'button plain', onclick: () => confirm('鍵を消すと、SSOで入れなくなります。IDとパスワードでは入れます。よろしいですか。') && send('', '鍵を消しました。')}, '鍵を消す')), said].filter(Boolean));
}
