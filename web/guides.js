import {el} from './common.js';

// The three who answer questions. They differ in name, colour and picture only: the server prepares every answer the same way.
// The keys and names are those of GUIDES in cavok/guides.py; each has a picture web/<key>.svg.
export const GUIDES = {
  hiyori: {name: 'ひより', from: '日和。穏やかに晴れた空'},
  nagisa: {name: 'なぎさ', from: '渚。波の寄せる海辺'},
  akane: {name: 'あかね', from: '茜色。夕焼けの空'},
};
const KEPT = 'cavok-guide';

export function chosen() {
  let key;
  try { key = localStorage.getItem(KEPT); } catch { /* storage is switched off */ }
  return Object.hasOwn(GUIDES, key) ? key : 'hiyori';
}
export const face = key => el('span', {class: 'face ' + key}, el('img', {src: key + '.svg', alt: ''}));
// Who gave an answer. Answers from before the three have no name.
export const signed = key => Object.hasOwn(GUIDES, key || '') && el('p', {class: 'who'}, face(key), el('b', {}, GUIDES[key].name), '（AI）');

export function chooser(picked) {
  const now = chosen();
  return el('fieldset', {class: 'guides'}, el('legend', {}, '答える人を選ぶ'), Object.entries(GUIDES).map(([key, g]) =>
    el('label', {class: key, title: g.from}, el('input', {type: 'radio', name: 'guide', value: key, checked: key === now, onchange: () => {
      try { localStorage.setItem(KEPT, key); } catch { /* the choice then lasts until the screen is closed */ }
      picked(key);
    }}), face(key), el('span', {}, g.name))));
}
