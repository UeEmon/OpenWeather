import {$, el, api, cost, usageRows, local, failure, header} from './common.js';

header('/usage');
const n = v => v.toLocaleString('ja-JP'), month = $('#month');
const tokens = u => `入力 ${n(u.input)}、出力 ${n(u.output)}トークン、${u.calls}回`;

async function show(which) {
  try {
    const [book, {documents}] = await Promise.all([api('usage' + (which ? '?month=' + encodeURIComponent(which) : '')), api('documents')]), kept = new Set(documents.map(d => d.id));
    $('#pick').hidden = !book.months.length;
    month.replaceChildren(...book.months.map(m => el('option', {value: m, selected: m === book.month}, m.replace(/(\d+)-0?(\d+)/, '$1年$2月'))));
    if (!book.months.length) return $('#total').replaceChildren(el('p', {}, 'まだ記録がありません。AIを使って資料を作ると、ここに出ます。'));
    $('#total').replaceChildren(el('p', {class: 'headline'}, cost(book.total, book.yen)), el('p', {}, tokens(book.total)), book.total.fund > 0 && el('p', {}, `このうち ${cost({usd: book.total.fund, unknown: 0}, book.yen)}は、寄付の利用枠から払いました。`) || '',
      el('ul', {class: 'stack'}, book.companies.map(c => el('li', {}, `${c.label}　${cost(c, book.yen)}`, el('div', {class: 'muted'}, tokens(c))))),
      el('p', {class: 'muted'}, `自分のAPIキーと、寄付の利用枠で使った分だけです。トークンは各社が返した数、金額は${book.checked}に調べた公表の単価から計算したものです（1ドル${book.yen}円、税や無料枠は入れていません）。請求の額は、AIの会社の画面で確かめてください。`));
    $('#list').replaceChildren(...book.documents.map(d => el('details', {}, el('summary', {}, `${d.flight}　${cost(d, book.yen)}`),
      el('p', {class: 'muted'}, `${local(d.at * 1000)}　${tokens(d)}`), usageRows(d.usage, book.yen), d.id === 'voice' ? '' : kept.has(d.id) ? el('a', {href: 'document.html?id=' + d.id}, '資料を開く') : el('p', {class: 'muted'}, 'この資料は消えています。'))));
  } catch (error) { $('#total').replaceChildren(failure(error)); }
}
month.onchange = () => show(month.value);
show();
