import {el, api, failure} from './common.js';

const PLACEHOLDER = '例 TAF RJTJ 220505Z 2206/2312 34010KT 9999 FEW030 BECMG 2212/2214 …';

// What the server understood of the text, so that a slip is seen before the forecast is used.
function understood(t) {
  return [el('p', {}, `発表 ${t.issued}　有効 ${t.valid}`),
    el('ul', {class: 'changes'}, t.groups.map(g => el('li', {}, el('b', {}, g.kind + ' ', el('br'), g.period), el('div', {}, g.text, g.unread && el('p', {class: 'notice'}, `読み取れない部分: ${g.unread}`)))))];
}

/* One aerodrome: the text, a look at what was read, then the use of it. info: {name, typed}; done(stations): called after a change. */
export function tafBox(code, info, done) {
  const text = el('textarea', {rows: '4', maxlength: '2000', autocapitalize: 'characters', autocomplete: 'off', spellcheck: 'false', class: 'telegram', placeholder: PLACEHOLDER}), said = el('div', {class: 'stack', 'aria-live': 'polite'});
  text.value = info.typed?.raw || '';
  const act = async (button, work) => { button.disabled = true; try { await work(); } catch (error) { said.replaceChildren(failure(error)); } button.disabled = false; };
  const check = el('button', {type: 'button', class: 'button', onclick: () => act(check, async () => {
    const sent = text.value, seen = await api('tafs/check', {station: code, text: sent});
    if (text.value !== sent) return;
    const use = el('button', {type: 'button', class: 'button main', onclick: () => act(use, async () => done((await api('tafs', {station: code, text: sent})).stations))}, 'このTAFを使う');
    said.replaceChildren(el('b', {}, '読み取った内容（日本時間）'), ...understood(seen), el('p', {class: 'muted'}, '原文と見比べて、合っていれば使います。'), use);
  })}, '読み取りを確かめる');
  text.oninput = () => said.replaceChildren();  // what was checked is no longer what is written
  const drop = info.typed && el('button', {type: 'button', class: 'button plain', onclick: () => act(drop, async () => done((await api('tafs/delete', {station: code})).stations))}, '入力を消す');
  return el('div', {class: 'typed stack'}, info.typed && el('p', {class: 'muted'}, `${info.typed.typed}に入力　有効 ${info.typed.valid}`),
    el('label', {}, `${info.name} ${code}のTAF（電文をそのまま）`, text), el('div', {class: 'row'}, check, drop), said);
}

/* The part of the plan screen. want(codes): the aerodromes of the plan; those without a collected TAF are asked for. */
export function tafPanel(root) {
  const box = root.querySelector('div'), notice = el('p', {class: 'notice', hidden: true}), boxes = el('div', {class: 'stack'});
  const other = el('select', {onchange: () => { if (other.value) { picked.add(other.value); show(); } }}), picked = new Set(), made = new Map();
  let stations = null, wanted = [];
  box.append(notice, boxes, el('label', {}, 'ほかの飛行場', other),
    el('p', {class: 'muted'}, '見てよく、使ってよい電文だけを入れてください。自分の資料だけに使い、AIを使う資料では、選んだAIの会社へも送ります。有効期間が終わると使いません。CAVOKがTAFを取得できたときは、取得したものを使います。'));

  function show() {
    const open = Object.keys(stations).filter(c => !stations[c].collected), asked = open.filter(c => wanted.includes(c)), missing = asked.filter(c => !stations[c].typed);
    const listed = open.filter(c => asked.includes(c) || picked.has(c) || stations[c].typed);
    for (const c of [...made.keys()]) if (!listed.includes(c)) made.delete(c);
    for (const c of listed) if (!made.has(c)) made.set(c, tafBox(c, stations[c], found => { stations = found; made.delete(c); show(); }));
    boxes.replaceChildren(...listed.map(c => made.get(c)));  // kept as they are, with what is being written in them
    other.replaceChildren(el('option', {value: ''}, '選んでください'), ...open.filter(c => !listed.includes(c)).map(c => el('option', {value: c}, `${stations[c].name} ${c}`)));
    notice.hidden = !missing.length;
    notice.textContent = `${missing.map(c => `${stations[c].name} ${c}`).join('、')}のTAFは取得できていません。電文があれば入力すると、この飛行の判定に使います。なくても資料は作れます。`;
    root.hidden = false;
    return missing.length > 0;
  }

  return {async want(codes) {
    const before = wanted;
    wanted = codes;
    try { stations ||= (await api('tafs')).stations; } catch { return; }  // the plan works without it
    if (show() && String(before) !== String(codes)) root.open = true;
  }};
}
