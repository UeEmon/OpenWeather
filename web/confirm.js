import {el, api, add, about, clock} from './common.js';
import {GUIDES, face} from './guides.js';

const EVERY = 30000;  // the times move on while the question is open
const time = t => clock(new Date(t + 9 * 3600000).toISOString()), minutes = s => Math.max(1, Math.ceil(s / 60));

// What the estimate rests on, and who pays. none: without AI, twice: planned at the ordinary price, cheap: at half the price.
export function basis(e, {none, twice, cheap}) {
  none ||= e.inhouse;
  return [!none && e.normal && el('p', {class: 'muted'}, `${e.from ? `自分の同じ条件の資料、直近${e.from}件の実績から出しました。` : '標準的な分量から計算した目安です。幅は、指摘を受けた書き直しの有無によります。'}1ドル${e.yen}円。`,
    twice && e.spare?.[1] < e.normal[1] && `ChatGPTとGeminiには、間に合えば半額の処理で頼みます。全て間に合うと、${about(e.spare)}です（資料）。`,
    twice && '予定時刻までに新しい発表があれば、変わった所だけを書き直す費用が加わります。変わった所が多いときは、もう1回分かかります。', cheap && e.video && `間に合わず通常で作ると、${about(add(e.normal, e.video))}です。`),
  !none && e.fund && el('p', {class: 'muted'}, `寄付の利用枠は、残り約${e.fund.left}円です。${e.fund.pays ? 'この費用は利用枠から払います。' : '利用枠では足りないため、自分のAPIキーで払います。キーがないときは作れません。'}${twice || cheap ? '予約では、作るときの残りで決まります。' : ''}`)].filter(Boolean);
}

function price(e, film, cheap) {
  const text = cheap ? e.cheap : e.normal, all = add(text, e.video);
  if (!all) return ['出せません', el('small', {}, '単価の分からないモデルを使うためです。')];
  if (!all[1]) return ['0円', el('small', {}, e.inhouse ? '部内の生成AIを使うので、AIの利用料はかかりません。' : 'AIを使わないので、費用はかかりません。')];
  return [about(all), film && el('small', {}, `資料 ${about(text)}、動画 ${about(e.video)}`)];
}

// "12/27 05:55〜06:00ごろ" for seconds from now.
function span([least, most]) {
  const now = Date.now(), from = time(now + least * 1000), to = time(now + most * 1000), [day, hour] = to.split(' ');
  return [from === to ? `${from}ごろ` : `${from}〜${from.startsWith(day + ' ') ? hour : to}ごろ`,
    el('small', {}, minutes(least) === minutes(most) ? `約${minutes(most)}分後` : `約${minutes(least)}〜${minutes(most)}分後`)];
}

const line = (name, ...value) => el('div', {}, el('dt', {}, name), el('dd', {}, value));
const briefer = key => line('ブリーフィングの担当', key ? el('span', {class: 'who'}, face(key), GUIDES[key].name) : ['おまかせ', el('small', {}, '6名からランダムに決めます。')]);
function ready(e) {
  if (e.planned) return line('作成完了予定時刻', `${clock(e.planned.by)}ごろまで`);
  return [line(e.time.video ? '作成完了予定時刻（資料）' : '作成完了予定時刻', span(e.time.document)), e.time.video && line('作成完了予定時刻（動画）', span(e.time.video))];
}

// Sentences that the person should read before ordering; none, and nothing is shown.
const KINDS = {jet: 'ジェット機', turboprop: 'ターボプロップ機', piston: 'ピストン機'};
// Without an altitude CAVOK recommends one, and along airways only, because it needs their MEA.
function open(order) {
  const ways = [['往路', order], ...(order.return ? [['復路', order.return]] : [])].filter(([, way]) => !way.altitude_ft);
  if (!ways.length) return null;
  const which = order.return ? ways.map(([name]) => name).join('と') + 'の' : '', kind = KINDS[order.performance];
  return `${which}巡航高度が未入力です。${kind ? kind + 'として、' : ''}推奨の高度を選んで資料を作ります。`
    + (ways.some(([, way]) => !way.waypoints?.some(p => p.via)) ? '航空路を使わない経路では、MEAが分からないため選べません。' : '');
}
const cautions = (e, order) => [
  open(order),
  e.planned?.late && '予定時刻までの時間が短いため、資料が間に合わないことがあります。',
  !e.planned && e.time.wait[1] > 0 && 'ほかの資料か動画を作っているため、その待ち時間を含めています。'].filter(Boolean);

/* Shows what this order will cost and when it will be ready. Resolves to true for 実施する and false for 修正する; an order that would be refused throws. */
export async function confirmed(order) {
  const ask = () => api('preview', order), first = await ask();
  const none = order.ai.writer === 'none', cheap = Boolean(order.cheap), body = el('div', {class: 'stack'});
  const show = e => body.replaceChildren(el('dl', {}, line('費用見積もり', price(e, Boolean(order.video), cheap)), ready(e), briefer(order.guide)),
    ...cautions(e, order).map(text => el('p', {class: 'notice'}, text)),
    ...basis(e, {none, twice: 'brief_at' in order && !cheap && !none, cheap}),
    el('p', {class: 'muted'}, e.planned ? (e.planned.late ? '完了予定は、今から作った場合の目安です。' : '完了予定は、ブリーフィングの5分前までにできるように作り始めるときの目安です。') : e.time.from ? `完了予定は、直近${e.time.from}件の作成時間から出した目安です。` : '完了予定は、作成時間の実績が少ないため、標準的な時間から出した目安です。'));
  const box = el('dialog', {class: 'order', 'aria-labelledby': 'order-title'}, el('div', {class: 'stack'},
    el('h2', {id: 'order-title'}, order.brief_at ? '飛行予定に加えますか？' : 'この内容で資料を作りますか？'), body,
    el('div', {class: 'row'}, el('button', {type: 'button', class: 'button', onclick: () => box.close()}, '修正する'),
      el('button', {type: 'button', class: 'button main', onclick: () => box.close('go')}, '実施する'))));
  show(first);
  document.body.append(box);
  const timer = setInterval(() => ask().then(show, () => {}), EVERY);  // a failure leaves the last figures
  return new Promise(resolve => {
    box.addEventListener('close', () => { clearInterval(timer); box.remove(); resolve(box.returnValue === 'go'); });
    box.showModal();
  });
}
