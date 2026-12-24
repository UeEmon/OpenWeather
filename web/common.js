export const $ = (selector, root = document) => root.querySelector(selector);

// Elements are built from text only: nothing that comes from a report, an AI or a document is ever parsed as HTML.
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key in node && typeof value !== 'string') node[key] = value;
    else node.setAttribute(key, value === true ? '' : value);
  }
  node.append(...children.flat(9).filter(c => c !== undefined && c !== null && c !== false && c !== ''));
  return node;
}

// The login ended while the screen was open.
export const enter = () => { if (location.pathname !== '/login') location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search); };

export async function api(path, body) {
  const response = await fetch('/api/' + path, body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) enter();
  if (!response.ok) throw Error(data.error || `通信できませんでした（${response.status}）。`);
  return data;
}

// A link only when it is a web address, so that data cannot carry a script.
export const web = url => /^https?:\/\//.test(url || '') ? url : null;
export const link = (url, text) => web(url) ? el('a', {href: url, target: '_blank', rel: 'noopener'}, text) : text;
export const clock = iso => { const m = /^\d{4}-(\d\d)-(\d\d)T(\d\d:\d\d)/.exec(iso || ''); return m ? `${+m[1]}/${+m[2]} ${m[3]}` : ''; };
export const local = iso => iso ? new Date(iso).toLocaleString('ja-JP', {timeZone: 'Asia/Tokyo', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'}) : 'なし';
export const level = ft => ft >= 14000 ? 'FL' + String(Math.round(ft / 100)).padStart(3, '0') : ft.toLocaleString('ja-JP') + 'ft';
// An aerodrome has a four-letter ICAO code; a heliport or a landing site has only its name.
export const icao = code => /^[A-Z]{4}$/.test(code || '') ? code : '';
// Money, as a range when it is one: 約160〜220円.
const yen = v => v < 1 ? '1円未満' : (v < 20 ? Math.round(v) : Math.round(v / 5) * 5).toLocaleString('ja-JP') + '円';
export const about = ([least, most]) => yen(least) === yen(most) ? (least < 1 ? yen(least) : `約${yen(least)}`) : `約${yen(least).replace('円', '')}〜${yen(most)}`;
export const add = (a, b) => a && b && [a[0] + b[0], a[1] + b[1]];
// The estimate of /api/estimate in words. cheap: at the price of the batch services.
export function forecast(e, film, cheap = false) {
  const text = cheap ? e.cheap : e.normal, all = add(text, e.video);
  if (!all) return '費用の目安は、単価の分からないモデルのため出せません。';
  if (!all[1]) return 'AIを使わないので、費用はかかりません。';
  return `費用の目安: ${about(all)}` + (film ? `（資料 ${about(text)}、動画 ${about(e.video)}）` : '');
}
export const WORK = {briefing_document: '資料の解説', fact_check: '資料の事実確認', video_script: '動画の原稿', video_check: '原稿の確認', speech: '音声', chart_choice: '質問の図選び', answer: '質問の回答', checker_trial: '確認のAIの比較'};
export const cost = (u, rate) => (u.usd ? about([u.usd * rate, u.usd * rate]) : u.unknown ? '' : '0円') + (u.unknown ? '（料金の分からない分を除く）' : '');
export function usageRows(usage, rate) {
  const n = v => v.toLocaleString('ja-JP');
  return el('ul', {class: 'stack'}, Object.entries(usage).map(([key, u]) => {
    const [step, model, batch] = key.split('/');
    return el('li', {}, `${WORK[step] || step}（${model}${batch ? '、半額の処理' : ''}）${u.calls}回　${cost(u, rate)}`,
      el('div', {class: 'muted'}, u.seconds ? `音声 ${Math.round(u.seconds)}秒` : `入力 ${n(u.input)}${u.cached ? `（うち割引 ${n(u.cached)}）` : ''}、出力 ${n(u.output)}トークン`));
  }));
}
// One list of every voice of every AI. Its value is 'AI/voice', or 'none'.
export function voices(select, ai, last) {
  const {choices, speakers, default: usual} = ai.voice, held = Object.entries(speakers).flatMap(([k, s]) => Object.keys(s.choices).map(v => `${k}/${v}`));
  select.replaceChildren(...choices.map(k => k === 'none' ? el('option', {value: k}, 'なし（字幕のみ）') : el('optgroup', {label: ai.labels[k] + (speakers[k].until ? `（${speakers[k].until.replaceAll('-', '/')}に提供終了）` : '')},
    Object.entries(speakers[k].choices).map(([v, told]) => el('option', {value: `${k}/${v}`}, v + (told && `（${told}）`))))));
  select.value = last === 'none' || held.includes(last) ? last : usual === 'none' ? usual : `${usual}/${speakers[usual].default}`;
}
export function voiceOf(select) {
  const [voice, speaker] = (select.value || 'none').split('/');
  return {voice, ...(speaker && {speaker})};
}
export const failure = error => el('p', {class: 'error', role: 'alert'}, error.message || String(error));

export function passage(p) {
  const place = [p.page && `p.${p.page}`, p.heading, p.version].filter(Boolean).join(' ');
  return el('details', {class: 'passage', id: 'ref-' + p.id},
    el('summary', {}, el('b', {}, p.title), el('span', {class: 'muted'}, ` ${p.publisher}${place ? '　' + place : ''}`)),
    el('blockquote', {}, p.text), web(p.url) && el('p', {class: 'credit'}, link(p.url, '元の資料を開く')));
}

export function header(current) {
  const pages = [['/', 'ブリーフィング'], ['/charts', '気象図'], ['/library', '資料'], ['/settings', '設定']];
  document.body.prepend(el('header', {class: 'top'}, el('div', {}, el('a', {class: 'brand', href: '/'}, 'CAVOK'),
    el('nav', {'aria-label': '画面'}, pages.map(([href, name]) => el('a', {href, 'aria-current': href === current ? 'page' : null}, name))))));
  const foot = el('footer', {class: 'foot no-print'}, current !== '/feedback' && el('a', {href: '/feedback?from=' + encodeURIComponent(location.pathname + location.search)}, 'CAVOKの不具合・改修の要望を送る'));
  document.body.append(foot);
  api('me').then(({sponsor}) => web(sponsor) && foot.append(link(sponsor, 'GitHub Sponsorsで寄付する')), () => {});  // without it the screen still works
}
