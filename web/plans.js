import {el, api, clock, failure, forecast} from './common.js';
import {GUIDES} from './guides.js';

const time = iso => clock(iso).split(' ')[1];

/* The planned flights with the time of their briefing. next: the line above the form that leads to them. flown(request): the words for one flight. */
export function planList(root, next, flown) {
  let shown = '';

  function state(p) {
    if (p.making) return [`${p.making.label}${p.making.progress?.[1] ? `（${p.making.progress[0]}/${p.making.progress[1]}）` : ''}`, 'busy'];
    if (p.started && p.document) {
      const n = p.news?.changes.length;
      return [!p.news ? '準備できました' : n ? `準備できました・${time(p.news.at)}までに新しい発表${n}件` : `準備できました・${time(p.news.at)}に確認、新しい発表なし`, 'ready'];
    }
    if (p.started) return ['資料がありません', 'failed'];
    return [`${clock(p.starts_at)}ごろから最新の気象で準備します${p.cheap ? '（割安プラン）' : ''}`, ''];
  }

  // What it will cost, or what making it once more would.
  function fee(p) {
    const box = el('p', {class: 'muted'}), {aircraft, detail} = p.request, cheap = p.cheap && !p.started;
    api('estimate', {...p.wishes, aircraft, detail, ...(p.request.return && {return: {}})}).then(e => { box.textContent = (p.document ? '作り直すときの' : '') + forecast(e, Boolean(p.wishes.video), cheap && !p.document); }, () => {});
    return box;
  }

  function row(p) {
    const said = el('div', {}), [words, look] = state(p), id = p.document || p.building;
    const act = async (button, what, body = {}) => {
      button.disabled = true;
      try { const {plan} = await api(`plans/${p.id}/${what}`, body); if (what === 'now') location.href = 'document.html?id=' + plan.building; else refresh(true); }
      catch (error) { said.replaceChildren(failure(error)); button.disabled = false; }
    };
    const at = el('input', {type: 'datetime-local', 'aria-label': 'ブリーフィングの予定時刻（日本時間）', value: p.brief_at.slice(0, 16)});
    const edit = el('div', {class: 'row', hidden: true}, at, el('button', {type: 'button', class: 'button', onclick: e => act(e.target, 'time', {brief_at: at.value})}, 'この時刻にする'));
    const gone = el('button', {type: 'button', class: 'button plain', onclick: () => { if (gone.dataset.sure) act(gone, 'delete'); else { gone.dataset.sure = 'yes'; gone.textContent = '本当に消す'; } }}, '消す');
    return el('li', {class: 'plan-row'}, flown(p.request), el('p', {class: 'brief'}, `ブリーフィング ${clock(p.brief_at)}`, p.wishes.video && '　動画あり', p.guide && `　担当 ${GUIDES[p.guide].name}`), !p.by && fee(p), p.by && el('p', {class: 'muted'}, p.by), el('p', {class: 'state ' + look}, words), p.error && failure(p.error),
      el('div', {class: 'row'}, id && el('a', {class: 'button main', href: 'document.html?id=' + id}, p.document && !p.started ? '前の資料を開く' : p.document ? 'ブリーフィングを開く' : '作成中の資料を開く'),
        p.making?.cheap === 'waiting' && !p.by && el('button', {type: 'button', class: 'button', onclick: e => act(e.target, 'now')}, '待たずに作る（通常の料金）'),
        !p.building && !p.by && el('button', {type: 'button', class: 'button', onclick: e => act(e.target, 'now')}, p.document ? '最新で作り直す' : '今すぐブリーフィング'),
        !p.building && !p.by && el('button', {type: 'button', class: 'button plain', onclick: () => { edit.hidden = !edit.hidden; }}, '時刻を変える'), gone), edit, said);
  }

  async function refresh(force = false) {
    try {
      const {plans} = await api('plans'), now = JSON.stringify(plans);
      if (now === shown && !force) return;
      if (!force && root.contains(document.activeElement) && document.activeElement.matches('input')) return;  // a time is being typed
      shown = now;
      const p = plans.find(x => !x.by && Date.parse(x.request.etd) > Date.now());
      next.hidden = !p;
      if (p) next.replaceChildren(el('a', {href: '#planned'}, `次のブリーフィング ${clock(p.brief_at)}　${p.request.names.departure}→${p.request.names.arrival}`));
      root.replaceChildren(...(plans.length ? plans.map(row) : [el('li', {class: 'muted'}, 'まだありません。「時刻を決める」で飛行計画を加えると、その時刻に合わせて資料ができます。')]));
    } catch (error) { shown = ''; root.replaceChildren(failure(error)); }
  }
  return {refresh};
}
