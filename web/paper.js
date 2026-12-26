import {$, el, api, failure} from './common.js';

// The document as it is on the screen, for the PDF: everything folded is open, and nothing is left to press.
function paper(page) {
  const copy = page.firstElementChild.cloneNode(true), swap = (node, tag, name) => { const plain = el(tag, {class: name}); plain.append(...node.childNodes); node.replaceWith(plain); };
  const talk = $('.talk', page);
  if ($('.q', talk)) copy.append(el('section', {class: 'sheet stack'}, el('h2', {}, '質問と回答'), [...talk.querySelectorAll(':scope>article')].map(a => a.cloneNode(true))));
  copy.querySelectorAll('.no-print,.jump,.rate,.spent').forEach(node => node.remove());
  copy.querySelectorAll('summary').forEach(node => swap(node, 'p', 'fold'));
  copy.querySelectorAll('details').forEach(node => swap(node, 'div', node.className));
  copy.querySelectorAll('button').forEach(node => swap(node, node.matches('.cite') ? 'span' : 'div', node.className));
  copy.querySelectorAll('svg').forEach(node => node.setAttribute('font-family', 'Noto Sans CJK JP'));
  copy.querySelectorAll('svg [paint-order]').forEach(node => {  // the PDF writer paints the white edge last, over the letters
    node.before(node.cloneNode(true));
    ['stroke', 'stroke-width', 'paint-order'].forEach(name => node.removeAttribute(name));
  });
  copy.querySelectorAll('a[href]:not([href^="#"])').forEach(node => node.setAttribute('href', node.href));
  const whole = document.implementation.createHTMLDocument(document.title);
  whole.documentElement.lang = 'ja';
  whole.body.append(el('main', {}, copy));
  return '<!doctype html>' + whole.documentElement.outerHTML;
}

// The button that makes the ZIP of a document and saves it.
export function packer(id, page) {
  const said = el('p', {class: 'muted', role: 'status'}, '資料のPDF、動画、気象図、電文、収集と解析のデータを、1つのZIPにまとめます。動画は、作ってある場合に入ります。');
  const button = el('button', {type: 'button', class: 'button', onclick: async () => {
    button.disabled = true;
    said.className = 'working';
    said.textContent = 'まとめています（1分ほどかかることがあります）';
    try {
      const {size, video} = await api(`documents/${id}/package`, {html: paper(page)});
      said.className = 'muted';
      said.textContent = `ZIPができました（${(size / 1048576).toFixed(1)}MB、動画${video ? 'あり' : 'なし'}）。保存が始まらないときは、もう一度押してください。`;
      location.href = `/api/documents/${id}/package.zip`;  // a download: this screen stays
    } catch (error) { said.className = ''; said.replaceChildren(failure(error)); }
    button.disabled = false;
  }}, '一式をZIPで保存');
  return el('div', {class: 'stack'}, button, said);
}
