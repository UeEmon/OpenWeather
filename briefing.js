const $=id=>document.getElementById(id);
const form=globalThis.document?.getElementById('bf-form');
const el=(tag,text,cls)=>{const e=document.createElement(tag);if(text!=null)e.textContent=text;if(cls)e.className=cls;return e;};
export function parseWaypoints(text){
 return text.split('\n').map(l=>l.trim()).filter(Boolean).map((line,i)=>{const p=line.split(/[,，\s]+/);
  if(p.length<3)throw Error(`経由地点${i+1}行目は「名前,緯度,経度」で入力してください。`);
  const lat=Number(p[p.length-2]),lon=Number(p[p.length-1]);if(!Number.isFinite(lat)||!Number.isFinite(lon))throw Error(`経由地点${i+1}行目の緯度・経度が数値ではありません。`);
  return {name:p.slice(0,-2).join(' ').slice(0,20)||`WP${i+1}`,lat,lon};});
}
async function setup(){
 try{const [opts,areas,sources]=await Promise.all(['/api/v1/briefings/options','/api/v1/areas','/api/v1/sources'].map(u=>fetch(u).then(r=>r.ok?r.json():null)));
  if(opts){for(const role of ['writer','checker','tts']){const s=form.elements[role];for(const c of opts[role].choices){const o=el('option',opts.labels[c]||c);o.value=c;o.selected=c===opts[role].default;s.append(o);}}
   $('bf-models').textContent='利用モデル: '+(Object.entries(opts.models).map(([k,m])=>`${opts.labels[k]} ${m}`).join(' / ')||'APIキー未設定（定型文のみ）');}
  for(const [id,a] of Object.entries(areas||{})){const o=el('option',a.name);o.value=id;form.elements.sea_area.append(o);}
  for(const code of sources?.['aviation-metar']?.stations||[]){const o=el('option');o.value=code;$('stations').append(o);}
 }catch{$('bf-message').textContent='設定を読み込めませんでした。';}
}
function renderJob(j,full){
 const box=el('div',null,'bf-job');const r=j.request||{};
 box.append(el('strong',`${r.departure} → ${r.arrival}`+(r.etd?`  ETD ${r.etd}`:'')));
 box.append(el('div',`${j.created_at?.replace('T',' ').slice(0,16)} ・ ${j.step_label}`+(j.step==='rendering'&&full?.progress!=null?` ${full.progress}%`:'')+(j.duration?` ・ ${j.duration}秒`:''),'meta'));
 const ai=j.ai||{};box.append(el('div',`原稿 ${ai.writer} ・ 事実確認 ${ai.checker} ・ 音声 ${ai.tts}`,'meta'));
 if(j.error)box.append(el('p',j.error,'err'));
 if(j.step==='done'){const v=el('video');v.controls=true;v.preload='metadata';v.src=`/api/v1/briefings/${j.id}/video.mp4`;box.append(v);
  const a=el('a','MP4をダウンロード');a.href=v.src;a.download=`briefing-${j.id}.mp4`;box.append(el('div')).append(a);}
 if(full?.script){const d=el('details');d.append(el('summary','原稿と事実確認'));
  for(const [i,s] of full.script.scenes.entries())d.append(el('p',`${i+1}. ${s.title}：${s.narration}`));
  for(const c of full.ai_meta?.checks||[])d.append(el('pre',`事実確認（${c.provider} ${c.model}）: ${c.ok?'指摘なし':c.issues.map(x=>`場面${x.scene}: ${x.problem}`).join('\n')}`));
  box.append(d);}
 return box;
}
let timer;
async function refresh(){
 clearTimeout(timer);
 try{const list=(await (await fetch('/api/v1/briefings')).json()).jobs;
  const boxes=await Promise.all(list.map(async j=>renderJob(j,j.step!=='queued'?await (await fetch(`/api/v1/briefings/${j.id}`)).json():null)));
  $('bf-jobs').replaceChildren(...boxes);
  if(list.some(j=>!['done','failed'].includes(j.step)))timer=setTimeout(refresh,5000);
 }catch{timer=setTimeout(refresh,15000);}
}
form?.addEventListener('submit',async e=>{
 e.preventDefault();const f=form.elements;$('bf-message').textContent='';
 try{const body={departure:f.departure.value.trim().toUpperCase(),arrival:f.arrival.value.trim().toUpperCase(),waypoints:parseWaypoints(f.waypoints.value),
   ai:{writer:f.writer.value,checker:f.checker.value,tts:f.tts.value}};
  if(f.sea_area.value)body.sea_area=f.sea_area.value;if(f.etd.value)body.etd=f.etd.value+'+09:00';
  const r=await fetch('/api/v1/briefings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const d=await r.json();
  if(!r.ok)throw Error(d.error||'作成できませんでした。');$('bf-message').textContent='受け付けました。完了まで数分かかります。';refresh();
 }catch(err){$('bf-message').textContent=err.message;}
});
if(form){setup();refresh();}
