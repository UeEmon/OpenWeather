import {$, el, api, failure} from './common.js';

// The six who brief. Each document has one, who answers its questions and speaks its video, each in their own way of speaking (cavok/guides.py); what is looked up is the same.
// The keys and names are those of GUIDES in cavok/guides.py; each has a square picture web/<key>.jpg, shown in a circle around the face.
export const GUIDES = {
  hiyori: {name: 'ひより', manner: '明るく親しみやすい'},
  nagisa: {name: 'なぎさ', manner: '落ち着いて知的'},
  akane: {name: 'あかね', manner: '活発ではきはき'},
  hayate: {name: 'はやて', manner: 'さわやかで行動的'},
  asahi: {name: 'あさひ', manner: '温かく面倒見がよい'},
  aoto: {name: 'あおと', manner: '冷静で丁寧'},
};
const is = key => Object.hasOwn(GUIDES, key || '');
export const face = key => el('span', {class: 'face ' + key}, el('img', {src: key + '.jpg', alt: ''}));
// Who gave an answer. Answers from before there were guides have no name.
export const signed = key => is(key) && el('p', {class: 'who'}, face(key), el('b', {}, GUIDES[key].name), '（AI）');
export const onDuty = key => is(key) && el('p', {class: 'who'}, face(key), '担当', el('b', {}, GUIDES[key].name), '（AI）');

// The choice on the plan form. Its value is a key, or '' for anyone.
export function chooser(last) {
  const card = (key, picture, name, manner) => el('div', {class: ('pick ' + key).trim()}, el('label', {}, el('input', {type: 'radio', name: 'guide', value: key, checked: key === (is(last) ? last : '')}), picture, el('b', {}, name), el('small', {}, manner)));
  return [card('', el('span', {class: 'face any', 'aria-hidden': 'true'}, '？'), 'おまかせ', '6名からランダムに決めます'), ...Object.entries(GUIDES).map(([key, g]) => card(key, face(key), g.name, g.manner))];
}

// Adds to each card of the chooser a button that plays the introduction (cavok/voices.py). Without them the choice still works.
export async function introductions(box, note) {
  let known;
  try { known = await api('voices'); } catch { return; }
  const {voices, can} = known, player = new Audio(), said = el('div', {class: 'said', hidden: true}), buttons = {};
  let current = null, asked = 0;  // whose voice is on, and which press was the last
  const explain = () => note.replaceChildren('声は「声を聞く」で確かめられます。' + (can && Object.values(voices).some(v => !v.url) ? 'まだ作っていない声は、最初に聞く人のGeminiのキー・OpenRouterか寄付の利用枠で1回だけ作ります（1人分 約1〜2円）。' : ''));
  const tell = (...parts) => { said.hidden = false; said.replaceChildren(...parts); };
  const mark = (key, state) => {
    for (const [k, b] of Object.entries(buttons)) {
      const text = k !== key ? '声を聞く' : {making: '準備中', playing: '止める'}[state];
      b.className = 'hear' + (k === key ? ' ' + state : '');
      b.setAttribute('aria-label', `${GUIDES[k].name}：${text}`);
      b.replaceChildren(text);
    }
    current = key;
  };
  const stop = () => { asked++; player.pause(); mark(null); };
  const words = (key, by) => [el('p', {}, el('b', {}, GUIDES[key].name), `「${voices[key].text}」`), by && el('p', {class: 'muted'}, `${by}によるAI合成音声です。`)].filter(Boolean);

  async function hear(key) {
    if (current === key) return stop();
    stop();
    const mine = asked, fresh = !voices[key].url;
    try {
      if (fresh) {
        mark(key, 'making');
        tell(...words(key), el('p', {class: 'working', role: 'status'}, can ? '声を作っています。10秒ほどかかります。' : '声を確かめています。'));
        voices[key] = await api('voices/' + key, {});
        explain();
        if (mine !== asked) return;
      }
      mark(key, 'playing');
      tell(...words(key, voices[key].by));
      player.src = voices[key].url;  // when it was there already, still within the press: Safari plays nothing later than that
      await player.play();
    } catch (error) {
      if (mine !== asked) return;
      mark(null);
      if (fresh && error.name === 'NotAllowedError') tell(...words(key, voices[key].by), el('p', {role: 'status'}, '声ができました。もう一度「声を聞く」を押すと再生します。'));
      else tell(...words(key), failure(error instanceof DOMException ? Error('声を再生できませんでした。もう一度お試しください。') : error), !can && !voices[key].url ? el('p', {}, el('a', {href: '/welcome'}, 'AIを使えるようにする')) : '');
    }
  }
  player.onended = () => mark(null);
  for (const key of Object.keys(GUIDES)) $('.pick.' + key, box).append(buttons[key] = el('button', {type: 'button', onclick: () => hear(key)}));
  mark(null);
  box.append(said);
  explain();
}
