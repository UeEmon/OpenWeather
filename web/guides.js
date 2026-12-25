import {el} from './common.js';

// The six who brief. Each document has one, who answers its questions and speaks its video; the server prepares every answer the same way.
// The keys and names are those of GUIDES in cavok/guides.py; each has a square picture in web/, shown in a circle around the face.
export const GUIDES = {
  hiyori: {name: 'ひより', picture: 'hiyori.jpg', manner: '明るく親しみやすい'},
  nagisa: {name: 'なぎさ', picture: 'nagisa.svg', manner: '落ち着いて知的'},
  akane: {name: 'あかね', picture: 'akane.svg', manner: '活発ではきはき'},
  hayate: {name: 'はやて', picture: 'hayate.svg', manner: 'さわやかで行動的'},
  asahi: {name: 'あさひ', picture: 'asahi.svg', manner: '温かく面倒見がよい'},
  aoto: {name: 'あおと', picture: 'aoto.svg', manner: '冷静で丁寧'},
};
const is = key => Object.hasOwn(GUIDES, key || '');
export const face = key => el('span', {class: 'face ' + key}, el('img', {src: GUIDES[key].picture, alt: ''}));
// Who gave an answer. Answers from before there were guides have no name.
export const signed = key => is(key) && el('p', {class: 'who'}, face(key), el('b', {}, GUIDES[key].name), '（AI）');
export const onDuty = key => is(key) && el('p', {class: 'who'}, face(key), '担当', el('b', {}, GUIDES[key].name), '（AI）');

// The choice on the plan form. Its value is a key, or '' for anyone.
export function chooser(last) {
  const card = (key, picture, name, manner) => el('label', {class: key}, el('input', {type: 'radio', name: 'guide', value: key, checked: key === (is(last) ? last : '')}), picture, el('b', {}, name), el('small', {}, manner));
  return [card('', el('span', {class: 'face any', 'aria-hidden': 'true'}, '？'), 'おまかせ', '6名からランダムに決めます'), ...Object.entries(GUIDES).map(([key, g]) => card(key, face(key), g.name, g.manner))];
}
