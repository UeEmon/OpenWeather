import {el, api, failure} from './common.js';

const REASONS = {wrong: '事実と違う', unclear: '分かりにくい', missing: '足りない', needless: '要らない', other: 'そのほか'};
let known = {};  // this person's ratings of the document on the screen

export async function rated(did) {
  known = (await api(`documents/${did}/feedback`).catch(() => ({rated: {}}))).rated;
}

// Two buttons under an explanation. A tap counts at once; the reasons and the comment can follow.
export function rate(did, target) {
  const box = el('div', {class: 'rate no-print'}), said = el('div', {'aria-live': 'polite'});
  const send = async (body, words, open) => {
    try { known = (await api(`documents/${did}/feedback`, {target, ...body})).rated; show(open); said.replaceChildren(el('p', {class: 'muted'}, words)); }
    catch (error) { said.replaceChildren(failure(error)); }
  };
  function form(mine) {
    const comment = el('textarea', {rows: '3', maxlength: '2000', placeholder: mine.verdict === 'bad' ? '例 実況では視程が回復しているのに、低いままと書いてある' : ''}), checks = Object.entries(REASONS).map(([k, name]) => [k, name, el('input', {type: 'checkbox', checked: mine.reasons.includes(k)})]);
    comment.value = mine.comment;
    return el('form', {class: 'stack', onsubmit: event => { event.preventDefault(); send({verdict: mine.verdict, reasons: checks.filter(c => c[2].checked).map(c => c[0]), comment: comment.value}, '送りました。ありがとうございます。'); }},
      mine.verdict === 'bad' && el('fieldset', {class: 'reasons'}, el('legend', {}, 'どこを直すとよいですか'), checks.map(([, name, input]) => el('label', {class: 'check'}, input, name))),
      el('label', {}, 'コメント（任意）', comment),
      el('div', {class: 'row'}, el('button', {class: 'button'}, 'コメントを送る'), el('button', {type: 'button', class: 'button plain', onclick: async () => {
        try { await api(`feedback/${mine.id}/delete`, {}); delete known[target]; show(); said.replaceChildren(el('p', {class: 'muted'}, '評価を取り消しました。')); } catch (error) { said.replaceChildren(failure(error)); }
      }}, '評価を取り消す')));
  }
  function show(open) {
    const mine = known[target];
    const button = (verdict, name) => el('button', {type: 'button', 'aria-pressed': String(mine?.verdict === verdict), onclick: () => mine?.verdict === verdict ? show(!box.querySelector('form')) : send({verdict, reasons: [], comment: mine?.comment || ''}, '評価を受け付けました。', true)}, name);
    box.replaceChildren(el('div', {class: 'verdicts'}, button('good', '役に立った'), button('bad', '直してほしい')), mine && open ? form(mine) : '', said);
  }
  show();
  return box;
}
