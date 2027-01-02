import {$, el, api, local, failure, header} from './common.js';

header('/feedback');
const form = $('#report'), list = $('#list'), from = new URLSearchParams(location.search).get('from') || '';
const ASK = {fault: ['どうしたら、どうなりましたか', '例 往復の計画で復路の高度を変えて「資料を作る」を押すと、前の高度のままになる'], wish: ['どう変わるとよいですか', '例 飛行予定を日付ごとに並べたい']};
const screen = `${/^\/(?!\/)/.test(from) ? '開いていた画面 ' + from.slice(0, 150) + '　' : ''}${navigator.userAgent}　${innerWidth}×${innerHeight}`.slice(0, 500);
let cases = null;  // the part of an administrator where the organisation's own AI is in use
let data, items = [], kind = '', state = 'open';

function ask() {
  const [label, example] = ASK[form.elements.kind.value];
  $('#ask').textContent = label;
  form.elements.comment.placeholder = example;
}
form.addEventListener('change', ask);
ask();
$('#with span').textContent = `調べるために、次の情報を付ける: ${screen}`;

form.addEventListener('submit', async event => {
  event.preventDefault();
  const button = $('button', form), {kind, title, comment, with: along} = form.elements;
  button.disabled = true;
  try {
    take(await api('feedback', {kind: kind.value, title: title.value, comment: comment.value, screen: along.checked ? screen : ''}));
    form.reset();
    ask();
    $('#said').replaceChildren(el('p', {role: 'status'}, '送りました。対応の状況は、下の一覧に出ます。'));
  } catch (error) { $('#said').replaceChildren(failure(error)); }
  button.disabled = false;
});

function entry(f) {
  const said = el('div', {'aria-live': 'polite'});
  const act = async (path, body) => { try { take(await api(`feedback/${f.id}/${path}`, body)); } catch (error) { said.replaceChildren(failure(error)); } };
  const drop = el('button', {type: 'button', class: 'button plain', onclick: () => confirm(`「${f.title}」を消しますか。元に戻せません。`) && act('delete', {})}, f.own ? '取り消す' : '消す');
  const reply = el('textarea', {rows: '2', maxlength: '2000'}), states = el('select', {}, Object.entries(data.states).map(([k, name]) => el('option', {value: k, selected: k === f.state}, name)));
  reply.value = f.reply;
  return el('li', {class: 'told'},
    el('p', {}, el('span', {class: 'level ' + (f.kind === 'fault' || f.verdict === 'bad' ? 'caution' : 'info')}, f.verdict ? data.verdicts[f.verdict] : data.kinds[f.kind]), (f.verdict !== 'good' || f.state !== 'done') && el('b', {class: 'state ' + ({new: 'busy', doing: 'busy', done: 'ready'}[f.state] || '')}, data.states[f.state])),
    el('h3', {}, f.title), el('p', {class: 'muted'}, [local(f.created * 1000), f.by, f.flight].filter(Boolean).join('　')),
    f.reasons.length > 0 && el('p', {}, f.reasons.join('、')), f.comment && el('p', {class: 'words'}, f.comment),
    f.quote && el('details', {}, el('summary', {}, '評価した文章'), el('p', {class: 'words'}, f.quote), el('p', {class: 'credit'}, `作成: ${f.made_by}`)),
    data.admin && f.screen && el('p', {class: 'credit'}, f.screen),
    f.document && (f.open_document ? el('p', {}, el('a', {href: 'document.html?id=' + f.document}, '資料を開く')) : el('p', {class: 'muted'}, '資料は消えています。')),
    !data.admin && f.reply && el('div', {class: 'notice'}, el('b', {}, '管理者から'), el('p', {class: 'words'}, f.reply)),
    data.admin ? el('details', {}, el('summary', {}, f.reply ? '対応と返事を直す' : '対応と返事を書く'), el('div', {class: 'stack'}, el('label', {}, '対応の状況', states), el('label', {}, '返事（送った人の画面に出ます。任意）', reply),
      el('div', {class: 'row'}, el('button', {type: 'button', class: 'button', onclick: () => act('state', {state: states.value, reply: reply.value})}, '保存'), cases && f.verdict === 'bad' && el('button', {type: 'button', class: 'button plain', onclick: () => cases.from(f)}, '訂正事例にする'), drop))) : el('div', {class: 'row'}, drop), said);
}

function show() {
  const wanted = items.filter(f => (!kind || f.kind === kind) && (!state || (state === 'open' ? ['new', 'doing'].includes(f.state) : f.state === state)));
  list.replaceChildren(...(wanted.length ? wanted.map(entry) : [el('li', {class: 'muted'}, items.length ? (data.more ? '読み込んだ範囲には、当てはまるものがありません。' : '当てはまるものはありません。') : 'まだありません。')]));
  $('#more').replaceChildren(data.more ? el('button', {type: 'button', class: 'button plain', onclick: async event => {
    event.target.disabled = true;
    try { const next = await api('feedback?before=' + items.at(-1).id); items = [...items, ...next.items]; data = next; show(); } catch (error) { $('#more').replaceChildren(failure(error)); }
  }}, '前のものを読み込む') : '');
}

function take(fresh) {
  data = fresh;
  items = fresh.items;
  $('#heading').textContent = data.admin ? '届いたもの' : '送ったもの';
  const pick = (label, value, choices, change) => el('label', {}, label, el('select', {onchange: e => { change(e.target.value); show(); }}, choices.map(([k, name]) => el('option', {value: k, selected: k === value}, name))));
  $('#filters').replaceChildren(pick('種類', kind, [['', '全て'], ...Object.entries(data.kinds).map(([k, name]) => [k, `${name}（未完了 ${data.open[k]}）`])], v => { kind = v; }),
    pick('状況', state, [['open', '未完了（未対応と対応中）'], ...Object.entries(data.states), ['', '全て']], v => { state = v; }));
  show();
}
api('feedback').then(async fresh => {
  if (!fresh.admin) state = '';
  else { const part = await import('./cases.js'); if (await part.ready) cases = part; }
  take(fresh);
}).catch(error => list.replaceChildren(el('li', {}, failure(error))));
