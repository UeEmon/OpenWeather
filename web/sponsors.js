// What comes back to donors: their own allowance, and the administrator's share.
import {$, el, api, failure, web} from './common.js';

const yen = (usd, rate) => `約${Math.round(usd * rate).toLocaleString('ja-JP')}円`, dollars = cents => '$' + (cents / 100).toLocaleString('en-US');
const day = seconds => new Date(seconds * 1000).toLocaleDateString('ja-JP', {timeZone: 'Asia/Tokyo'});
const box = $('#allowance'), share = $('#share');

function mine(a) {
  const said = el('div', {'aria-live': 'polite'}), send = async (what, body = {}) => {
    try { mine(await api('sponsors/' + what, body)); } catch (error) { said.replaceChildren(failure(error)); }
  };
  const account = a.account, button = (what, text, sure) => el('button', {class: 'button', onclick: () => (!sure || confirm(sure)) && send(what)}, text);
  const away = () => [el('p', {}, `GitHubの ${account.login} と結び付いています。`),
    ...(account.home === 'leaving' ? [el('p', {class: 'error'}, 'SenroLabに戻している途中です。SenroLabに伝わるまで、どちらでも使えません。'), button('leave', 'もう一度SenroLabに伝える')] : [
      el('p', {}, '還元を使う場所: ', el('b', {}, 'SenroLab')), el('p', {class: 'muted'}, '還元は、SenroLabかCAVOKのどちらか一方で使えます。あとから変えられます。先に使った分は、変えた先でも引かれます。変えるときに、GitHubのユーザー名・番号と、使った額・日時を、同じ運営者のSenroLabと送り合います。'),
      el('div', {class: 'row'}, a.ready ? button('come', 'CAVOKで使う', '還元をCAVOKで使いますか。SenroLabでは、寄付によるAIの利用枠を使えなくなります。') : el('p', {class: 'muted'}, 'CAVOKでの還元は、まだ始まっていません。'), forget())])];
  const forget = () => el('button', {class: 'button plain', onclick: () => confirm('GitHubアカウントとの結び付けを解除しますか。') && send('forget')}, '結び付けを解除する');
  const claim = () => el('form', {class: 'stack', onsubmit: event => { event.preventDefault(); send('claim', {login: event.target.elements.login.value}); }},
    el('label', {}, '寄付に使うGitHubのユーザー名', el('input', {name: 'login', required: true, maxlength: '40', autocomplete: 'off', autocapitalize: 'none', value: account?.login || ''})), el('button', {class: 'button'}, account ? '確認の文字を作り直す' : '次へ'));
  box.replaceChildren(el('h3', {}, 'AIの利用枠'), ...(account?.linked && account.home !== 'cavok' ? away() : account?.linked ? [
    el('p', {}, el('b', {}, `残り ${yen(a.left, a.yen)}`), `　GitHubの ${account.login} の寄付`),
    a.lots.length > 0 && el('ul', {}, a.lots.map(l => el('li', {}, `${yen(l.usd, a.yen)}　${day(l.expires)}まで`))),
    a.donations.length > 0 ? el('details', {}, el('summary', {}, '寄付と還元の記録'), el('ul', {}, a.donations.map(d => el('li', {}, `${day(d.at)}　${dollars(d.cents)} の${d.rate}%　${yen(d.usd, a.yen)}`)))) : el('p', {class: 'muted'}, 'このアカウントの寄付の記録は、まだありません。GitHubからの知らせは、ふつう数分で届きます。'),
    el('p', {class: 'muted'}, '残りが足りるあいだは、資料・動画・質問の費用を利用枠から先に払います。足りないときは自分のAPIキーを使います。金額はドルで数え、円は目安です。'),
    el('p', {class: 'muted'}, '還元を使う場所はCAVOKです。SenroLabでは使えません。'),
    button('leave', 'SenroLabで使う', '還元をSenroLabで使いますか。CAVOKの利用枠は使えなくなります。')] : account ? [
    el('p', {}, `GitHubの ${account.login} が自分のものだと確かめます。`),
    el('ol', {class: 'stack', style: 'padding-left:1.6em'}, el('li', {}, el('a', {href: 'https://github.com/settings/profile', target: '_blank', rel: 'noopener'}, 'GitHubのプロフィールの設定'), 'を開き、Bioに次の文字を足して保存します。', el('p', {}, el('code', {}, account.code))), el('li', {}, '下のボタンを押します。終わったら、足した文字は消してかまいません。')),
    el('div', {class: 'row'}, el('button', {class: 'button main', onclick: () => send('prove')}, '確かめる'), el('button', {class: 'button plain', onclick: () => send('forget')}, 'やめる')), el('details', {}, el('summary', {}, 'ユーザー名を直す'), claim())] : [
    el('p', {}, '寄付した人は、GitHubアカウントを結び付けると利用枠を使えます。寄付の前でもあとでもかまいません。'), claim()]).filter(Boolean), said);
}

const STATES = {active: '継続中', pending_cancellation: '終了予定', cancelled: '終了'};
function donors(d) {
  const said = el('div', {'aria-live': 'polite'}), rate = el('input', {type: 'number', min: '0', max: '100', step: '1', required: true, value: String(d.rate), style: 'width:6em;margin:0', 'aria-label': '還元率（%）'});
  const example = el('p', {class: 'muted'}), show = () => { example.textContent = `例: $5 の寄付で ${yen(5 * rate.value / 100, d.yen)}分`; };
  rate.oninput = show;
  show();
  share.replaceChildren(
    !d.ready && el('p', {class: 'error'}, '還元はまだ止まっています。GitHub SponsorsのWebhookと、サーバーの CAVOK_SPONSORS_WEBHOOK_SECRET、CAVOK_SENROLAB_SECRET の設定が必要です。') || '',
    el('p', {}, '寄付額のうち、寄付した本人のAI利用枠に返す割合です。枠の費用は、最初の管理者のAPIキーで払います。'),
    el('form', {class: 'row', onsubmit: async event => {
      event.preventDefault();
      try { donors(await api('sponsors/rate', {rate: rate.valueAsNumber})); $('#share-said').replaceChildren(el('p', {role: 'status'}, '保存しました。')); } catch (error) { said.replaceChildren(failure(error)); }
    }}, el('span', {}, '還元率'), rate, '%', el('button', {class: 'button'}, '保存')), example,
    el('p', {class: 'muted'}, `変えた率は、このあとの寄付と、毎月の寄付の次の月から使います。毎月の寄付の枠は次の月まで、1回だけの寄付の枠は${d.days}日で切れます。`),
    d.donors.length > 0 ? el('ul', {class: 'stack'}, d.donors.map(p => el('li', {}, el('b', {}, p.login), `　${p.person || 'CAVOKの利用者に未連携'}`, p.home === 'cavok' ? '　CAVOKで使用' : '　SenroLabで使用',
      el('div', {class: 'muted'}, p.going.map(g => `${dollars(g.cents)}（${g.one_time ? '1回 ' + day(g.created) : '毎月、' + STATES[g.state]}）`).join('、')),
      el('div', {class: 'muted'}, `還元の合計 ${yen(p.given, d.yen)}　使った分 ${yen(p.used, d.yen)}　残り ${yen(p.left, d.yen)}`)))) : el('p', {class: 'muted'}, '寄付の記録はまだありません。'), said);
  said.id = 'share-said';
}

api('me').then(async ({user, sponsor, giveback}) => {
  if (!user) return;
  if (giveback) $('#return-told').textContent = `寄付額の${giveback}%分を、寄付した本人がCAVOKかSenroLabのどちらかで、AIに使える利用枠としてお返しします。`;
  const own = await api('sponsors/me');
  if (web(sponsor) && giveback || own.account) { box.hidden = $('#support').hidden = false; mine(own); }
  if (user.role === 'admin') { $('#donors').hidden = false; donors(await api('sponsors')); }
}).catch(error => { $('#donors').hidden = false; share.replaceChildren(failure(error)); });
