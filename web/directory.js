// How people come in on the premises: three ways that the administrator switches, and the settings of the directory.
import {$, el, api, failure} from './common.js';

const NOTES = {by_link: 'メールもほかの仕組みも要りません。職員番号などのIDで登録できます。', by_mail: '本人がメールアドレスで登録します。部内のメールサーバーと、HTTPSでの接続が要ります。',
  by_directory: '本人が、いつものIDとパスワードで入ります。名簿で止めた人は、1時間以内に使えなくなります。'};
let drawn = false;

/* data: the overview of the people. turn(change): switches and resolves when it is done; again(): reads the people once more. */
export function ways(data, turn, again) {
  $('#ways').hidden = false;
  if (!drawn) {
    drawn = true;
    $('#entry').replaceChildren(el('div', {id: 'way-list', class: 'stack'}), el('div', {id: 'way-said', 'aria-live': 'polite'}), el('details', {id: 'directory'}, el('summary', {}, '職員アカウントの名簿につなぐ'), el('div', {class: 'stack'})));
    api('directory').then(d => form(d, again), error => $('#directory .stack').replaceChildren(failure(error)));
  }
  const need = {by_mail: !data.mail.ready && 'メールの送信が未設定です。サーバーの設定（CAVOK_SMTP_URL など）が要ります。', by_directory: !data.directory && '下の「職員アカウントの名簿につなぐ」で、先に設定します。'};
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
