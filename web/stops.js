import {el} from './common.js';
import {pickPlace} from './pick.js';

const LIMIT = 5, POINT = 'point';

/* The places a way goes by: an aerodrome to land at, or a point by latitude and longitude to stay over or only to pass.
   groups(): the choices of aerodromes; places(): what is known of them; changed(): called after every change; spots(): the operator's own names for places; ends(): [departure, arrival], each {name, lat, lon} or null, for the map; explain: with the note on how to use it. */
export function stopList(root, position, groups, places, changed, spots, ends, explain = true) {
  const list = el('ol', {class: 'stops'}), add = el('div', {class: 'row'}, el('button', {type: 'button', class: 'button', onclick: async () => { const p = await onMap(); if (p) { row(p); renumber(); changed(); } }}, '地図から経由地を加える'),
    el('button', {type: 'button', class: 'button plain', onclick: () => { row(); renumber(); }}, '入力して加える'));
  const hint = el('p', {class: 'muted'}, '飛行場か、任意の地点を加えられます。とどまる時間を入れると、その間の天気も資料に入ります。到着予定は、とどまる時間を含めて入れてください。出発地に戻る飛行は、到着地を出発地と同じにします。');
  let rows = [];
  if (explain) root.append(hint);
  root.append(list, add);

  // The map, with the other stops on it. item: the stop to move, if there is one.
  function onMap(item) {
    const others = rows.map((r, i) => { try { return r === item ? null : r.read(i + 1); } catch { return null; } }), now = item ? rows.indexOf(item) : rows.length;
    let start = null;
    try { start = item?.read(now + 1); } catch { /* nothing entered yet */ }
    const codes = groups().flatMap(g => [...g.querySelectorAll('option')].map(o => o.value));
    return pickPlace({title: `経由地${now + 1}を地図から選ぶ`, start, stops: others, at: now, ends: ends(), spots: spots(),
      aerodromes: codes.map(code => ({place: code, ...places()[code]}))});
  }

  function row(kept = {}) {
    const kind = el('select', {}), name = el('input', {type: 'text', maxlength: '20', placeholder: '例 訓練海域', value: kept.place ? '' : kept.name || ''});
    const place = el('input', {type: 'text', placeholder: '例 38.5, 139.2', value: kept.place || kept.lat === undefined ? '' : `${kept.lat}, ${kept.lon}`});
    const own = spots(), known = el('select', {onchange: event => { const s = own[+event.target.value]; if (!event.target.value) return; if (s.code in places()) item.refresh(s.code); if (kind.value === POINT) { name.value = s.name; place.value = `${s.lat}, ${s.lon}`; } }},
      el('option', {value: ''}, '選んでください'), own.map((s, i) => el('option', {value: String(i)}, s.name)));
    const minutes = el('input', {type: 'number', inputmode: 'numeric', min: '0', max: '600', step: '1', value: String(kept.hold_min ?? 30)}), title = el('b', {}), point = el('div', {class: 'fields wide'}, own.length > 0 && el('label', {class: 'wide'}, '登録した地点', known), el('label', {}, '名前（任意）', name), el('label', {}, '緯度, 経度', place));
    const time = el('span', {});
    const map = el('button', {type: 'button', class: 'button', onclick: async () => {
      const p = await onMap(item);
      if (!p) return;
      item.refresh(p.place || POINT);
      if (!p.place) {
        place.value = `${p.lat}, ${p.lon}`;
        if (p.name !== undefined) name.value = p.name;
      }
      known.value = '';
      changed();
    }}, '地図から選ぶ');
    const button = (text, act) => el('button', {type: 'button', class: 'button plain', onclick: () => { act(); renumber(); changed(); }}, text);
    const up = button('前へ', () => { const i = rows.indexOf(item); rows.splice(i - 1, 0, ...rows.splice(i, 1)); });
    const box = el('li', {class: 'fields'}, el('div', {class: 'row wide'}, title, up, button('外す', () => { rows = rows.filter(r => r !== item); })),
      el('div', {class: 'wide'}, map), el('label', {}, '場所', kind), el('label', {}, time, minutes), point);
    const show = () => { point.hidden = kind.value !== POINT; time.textContent = kind.value === POINT ? '上空にとどまる時間（分。0は通過だけ）' : '着陸している時間（分）'; };
    const item = {box, title, up,
      refresh(value = kind.value) {
        kind.replaceChildren(el('option', {value: POINT}, '緯度・経度の地点'), ...groups());
        kind.value = value;
        if (kind.selectedIndex < 0) kind.value = POINT;
        show();
      },
      read(number) {
        const stay = minutes.value.trim() === '' ? 0 : Math.round(+minutes.value);
        if (kind.value !== POINT) { const {name: called, lat, lon} = places()[kind.value]; return {place: kind.value, name: called, lat, lon, hold_min: stay}; }
        const at = position(place.value);
        if (!at) throw Error(`経由地${number}は、「緯度, 経度」の形で入れてください。`);
        return {name: name.value.trim() || `経由地${number}`, ...at, hold_min: stay};
      }};
    box.addEventListener('change', () => { show(); changed(); });
    item.refresh(kept.place || POINT);
    rows.push(item);
  }

  function renumber() {
    rows.forEach((r, i) => { r.title.textContent = `経由地${i + 1}`; r.up.hidden = i === 0; });
    list.replaceChildren(...rows.map(r => r.box));
    add.hidden = rows.length >= LIMIT;
  }

  return {
    read: () => rows.map((r, i) => r.read(i + 1)),
    fill(stops) { rows = []; stops.slice(0, LIMIT).forEach(row); renumber(); },
    refresh() { rows.forEach(r => r.refresh()); },
  };
}
