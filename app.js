import {readSettings,writeSettings} from './browser-settings.mjs';
import {setupAreas,prepareArea,refreshBathymetry} from './areas.js';
import {cities,describe,forecastURL,validate,marineURL,hourlyIndices,groupSources,sourceState,analysisGroups,analysisLevels,analysisState} from './weather.mjs';
const $=id=>document.getElementById(id);
const num=x=>Number.isFinite(x)?Math.round(x):'—';
const weekday=s=>new Intl.DateTimeFormat('ja-JP',{month:'numeric',day:'numeric',weekday:'short',timeZone:'Asia/Tokyo'}).format(new Date(`${s}T12:00:00+09:00`));
function collectionNote(d){const m=d._meta;if(!m)return '';if(m.stale)return ' ⚠ 保存データが古くなっています';if(m.last_collection_failed)return ' ⚠ 更新失敗・前回の保存データを表示';return ' · 共通データAPI経由';}
let controller,latestWeather,latestMarine;
let timelineMode='24';try{const saved=readSettings(localStorage).window;if(['history','24','36'].includes(saved))timelineMode=saved;}catch{}
function clear(){latestWeather=null;latestMarine=null;for(const id of ['temperature','feels','high','low','humidity','wind','rain','sunset'])$(id).textContent='—';$('hours').replaceChildren();$('days').replaceChildren();$('condition').textContent='天気を取得しています';$('updated').textContent='Open-Meteo の公開データを使用';$('hero-icon').textContent='☁';}
function render(d){const c=d.current, daily=d.daily,h=d.hourly;
 $('temperature').textContent=num(c.temperature_2m);$('feels').textContent=num(c.apparent_temperature);$('high').textContent=num(daily.temperature_2m_max[0]);$('low').textContent=num(daily.temperature_2m_min[0]);
 const [icon,label]=describe(c.weather_code,!!c.is_day);$('condition').textContent=label;$('hero-icon').textContent=icon;
 $('humidity').textContent=`${num(c.relative_humidity_2m)} %`;$('wind').textContent=`${Number.isFinite(c.wind_speed_10m)?c.wind_speed_10m.toFixed(1):'—'} m/s`;$('rain').textContent=`${Number.isFinite(c.precipitation)?c.precipitation:'—'} mm`;$('sunset').textContent=daily.sunset[0]?.slice(11,16)||'—';
 $('updated').textContent=`データ時刻 ${c.time.replace('T',' ')} JST · モデル推定値${collectionNote(d)}`;
 latestWeather=d;renderWeatherHours(d);
 daily.time.forEach((t,i)=>{const el=document.createElement('div');el.className='day';el.innerHTML='<span class="day-label"></span><span class="weather-icon"></span><span class="precip"></span><span class="range"><span></span><i></i></span><strong></strong>';el.querySelector('.day-label').textContent=i===0?'今日':weekday(t);const [ic,desc]=describe(daily.weather_code[i]);el.querySelector('.weather-icon').textContent=ic;el.querySelector('.weather-icon').title=desc;el.querySelector('.precip').textContent=num(daily.precipitation_probability_max[i])+'%';el.querySelector('.range span').textContent=num(daily.temperature_2m_min[i])+'°';el.querySelector('strong').textContent=num(daily.temperature_2m_max[i])+'°';$('days').append(el);});
}
function renderWeatherHours(d){const h=d.hourly;$('hours').replaceChildren();hourlyIndices(h.time,timelineMode).forEach(i=>{const t=h.time[i];const el=document.createElement('div');el.className='hour';const [ic,desc]=describe(h.weather_code[i],!!h.is_day[i]);el.innerHTML=`<time></time><span class="weather-icon"></span><strong></strong><small></small>`;el.querySelector('time').textContent=t.slice(5,10).replace('-','/')+' '+t.slice(11,16);el.querySelector('time').dateTime=t+'+09:00';el.querySelector('span').textContent=ic;el.querySelector('span').title=desc;el.querySelector('strong').textContent=num(h.temperature_2m[i])+'°';el.querySelector('small').textContent='☂ '+num(h.precipitation_probability[i])+'%';$('hours').append(el);});}
function renderMarineHours(d){const h=d.hourly;$('marine-hours').replaceChildren();if(!h?.time)return;hourlyIndices(h.time,timelineMode).forEach(i=>{const t=h.time[i];const el=document.createElement('div');el.className='hour marine-hour';const time=document.createElement('time');time.textContent=t.slice(5,10).replace('-','/')+' '+t.slice(11,16);time.dateTime=t+'+09:00';const value=document.createElement('strong');value.textContent=Number.isFinite(h.wave_height[i])?h.wave_height[i].toFixed(1)+' m':'—';const sub=document.createElement('small');sub.textContent=`周期 ${Number.isFinite(h.wave_period[i])?h.wave_period[i].toFixed(1):'—'} 秒`;el.append(time,value,sub);$('marine-hours').append(el);});}
async function loadMarine(city,own){
 for(const id of ['wave','period','direction','sea-temp'])$(id).textContent='—';
 $('marine-hours').replaceChildren();$('marine-status').textContent='海象データを取得しています';$('coordinates').textContent=`北緯 ${city.lat.toFixed(2)}° / 東経 ${city.lon.toFixed(2)}°`;
 try{const response=await fetch(marineURL(city),{signal:own.signal});if(!response.ok)throw Error('marine API');const d=await response.json();if(controller!==own)return;const c=d.current;if(!c||!Number.isFinite(c.wave_height))throw Error('no marine data');
 const set=(id,v,digits)=>$(id).textContent=Number.isFinite(v)?v.toFixed(digits):'—';
 set('wave',c.wave_height,1);set('period',c.wave_period,1);set('direction',c.wave_direction,0);set('sea-temp',c.sea_surface_temperature,1);
 $('marine-status').textContent=`データ時刻 ${c.time.replace('T',' ')} JST · 海洋モデル推定値（観測値ではありません）${collectionNote(d)}`;
 latestMarine=d;renderMarineHours(d);
 }catch(e){if(controller===own)$('marine-status').textContent='海象データを取得できませんでした。「更新」で再試行できます。';}
}
async function loadSupplemental(areaId,own){
 $('sst-analysis').textContent='確定海面水温解析を確認しています。';
 try{const r=await fetch(`/api/v1/sst-analysis?area=${encodeURIComponent(areaId)}`,{signal:own.signal});if(!r.ok)throw Error();const d=await r.json();if(controller!==own)return;$('sst-analysis').textContent=`NOAA/NCEI OISST v2.1 Final：${d.sea_surface_temperature.toFixed(2)}°C（対象 ${d.data_time}）。約2週間遅れの解析で、現在の水温ではありません。CoastWatch ERDDAP経由・海日和が抽出。${collectionNote(d)}`;}catch{if(controller===own)$('sst-analysis').textContent='NOAA確定海面水温解析は未取得または利用できません。';}
}
function levelBadge(level){const badge=document.createElement('span');badge.className='level level-'+level;badge.textContent=analysisLevels[level].label;return badge;}
function renderAnalysisInfo(metas){
 const total=level=>analysisGroups.flatMap(g=>g.items).filter(i=>i.level===level).length;
 $('analysis-levels').replaceChildren(...Object.entries(analysisLevels).map(([level,{description}])=>{const p=document.createElement('p');p.append(levelBadge(level),`${description}（${total(level)}件）`);return p;}));
 const table=document.createElement('table');table.innerHTML='<thead><tr><th scope="col">情報</th><th scope="col">分かることと使い方</th><th scope="col">更新</th><th scope="col">CAVOKでの扱い</th></tr></thead>';
 for(const group of analysisGroups){
  const body=document.createElement('tbody'),heading=document.createElement('tr'),title=document.createElement('th'),count=document.createElement('small');
  heading.className='source-group';title.colSpan=4;title.scope='rowgroup';title.textContent=group.label;const n=level=>group.items.filter(i=>i.level===level).length;count.textContent=Object.keys(analysisLevels).filter(n).map(level=>`${analysisLevels[level].label} ${n(level)}件`).join(' · ');title.append(count);heading.append(title);body.append(heading);
  for(const item of group.items){const row=document.createElement('tr'),name=document.createElement('td'),link=document.createElement('a'),provider=document.createElement('small');link.textContent=item.name+' ↗';link.href=item.url;link.target='_blank';link.rel='noopener noreferrer';provider.textContent=item.provider;name.append(levelBadge(item.level),link,provider);const about=document.createElement('td'),use=document.createElement('strong'),how=document.createElement('p');use.textContent=item.use;how.textContent=item.how;about.append(use,how);row.append(name,about);for(const v of [item.update,analysisState(item,metas)]){const cell=document.createElement('td');cell.textContent=v;row.append(cell);}body.append(row);}
  table.append(body);
 }
 $('analysis-info').replaceChildren(table);
}
async function showCollectionStatus(){
 const areaId=cities[$('city').value]?.apiArea||$('city').value;
 try{const [a,b]=await Promise.all([fetch('/api/v1/status?area='+encodeURIComponent(areaId)),fetch('/api/v1/sources')]);if(!a.ok||!b.ok)return;const status=await a.json(),sources=await b.json();
 const metas=Object.fromEntries(Object.entries(status.datasets).map(([kind,areas])=>[kind,areas[areaId]||areas._global]).filter(([,meta])=>meta));
 renderAnalysisInfo(metas);
 const table=document.createElement('table');table.innerHTML='<thead><tr><th scope="col">データ</th><th scope="col">取得間隔</th><th scope="col">最終取得（日本時間）</th><th scope="col">次回取得予定（日本時間）</th><th scope="col">状態</th></tr></thead>';
 const fmt=t=>t?new Date(t).toLocaleString('ja-JP',{timeZone:'Asia/Tokyo'}):'—';
 for(const group of groupSources(Object.keys(metas))){
  const body=document.createElement('tbody'),heading=document.createElement('tr'),title=document.createElement('th'),count=document.createElement('small');
  const attention=group.kinds.filter(kind=>sourceState(metas[kind])!=='取得済み').length;
  heading.className='source-group';title.colSpan=5;title.scope='rowgroup';title.textContent=group.label;count.textContent=`${group.kinds.length}件${attention?` · 要確認 ${attention}件`:''}`;title.append(count);heading.append(title);body.append(heading);
  for(const kind of group.kinds){const meta=metas[kind],row=document.createElement('tr');const cells=[sources[kind]?.name||kind,meta.collection_interval_seconds>=86400?`${Math.round(meta.collection_interval_seconds/86400)}日`:`${Math.round(meta.collection_interval_seconds/60)}分`,fmt(meta.fetched_at),fmt(meta.next_attempt_at),sourceState(meta)];for(const v of cells){const cell=document.createElement('td');cell.textContent=v;row.append(cell);}body.append(row);}
  table.append(body);
 }
 $('collection-status').replaceChildren(table);}catch{}
}
async function showBulletins(){
 const root=$('bulletins');root.replaceChildren();
 for(const [kind,label] of [['jma-marine-bulletins','海上図・海上の電文'],['jma-typhoon-bulletins','台風の電文']]){
  const heading=document.createElement('h3'),list=document.createElement('ul');heading.textContent=label;root.append(heading,list);
  const note=text=>{const li=document.createElement('li');li.textContent=text;list.append(li);};
  try{const r=await fetch('/api/v1/'+kind);if(!r.ok)throw Error();const d=await r.json();
   for(const item of d.items.slice(0,3)){const li=document.createElement('li'),link=document.createElement('a');link.textContent=item.title+' · '+item.issued_at;link.href=item.source_url;link.target='_blank';link.rel='noopener noreferrer';li.append(link);list.append(li);}
   if(!d.items.length)note('取得した索引に該当する電文はありません。');
  }catch{list.replaceChildren();note('索引は未取得または利用できません。');}
 }
}
async function load(){controller?.abort();const own=new AbortController();controller=own;clear();$('status').textContent='';$('refresh').disabled=true;$('refresh').textContent='取得中…';const city=cities[$('city').value];$('place').textContent=city.name;const timeout=setTimeout(()=>own.abort(),15000);let marineTask=Promise.resolve(),extraTask=Promise.resolve();
 try{await prepareArea(city);if(controller!==own)return;refreshBathymetry(city,city.apiArea||$('city').value);marineTask=loadMarine(city,own);extraTask=loadSupplemental(city.apiArea||$('city').value,own);showCollectionStatus();const res=await fetch(forecastURL(city),{signal:own.signal});if(!res.ok)throw Error(`HTTP ${res.status}`);const d=validate(await res.json());if(controller!==own)return;render(d);}catch(e){if(controller!==own)return;$('condition').textContent='天気を取得できませんでした';$('status').textContent='予報に接続できませんでした。インターネット接続を確認して、もう一度お試しください。';const b=document.createElement('button');b.textContent='再試行';b.className='outline';b.onclick=load;$('status').append(b);}finally{await Promise.all([marineTask,extraTask]);clearTimeout(timeout);if(controller===own){$('refresh').disabled=false;$('refresh').textContent='↻ 更新';}}}
try{const saved=localStorage.getItem('umibiyori-area');if(cities[saved])$('city').value=saved;}catch{}
$('date').textContent=new Intl.DateTimeFormat('ja-JP',{dateStyle:'full',timeZone:'Asia/Tokyo'}).format(new Date())+' · 日本時間';
$('timeline').addEventListener('change',()=>{timelineMode=$('timeline').value;try{writeSettings(localStorage,{window:timelineMode});}catch{}const history=timelineMode==='history';$('hourly-title').textContent=history?'洋上気象・過去12時間のモデル値':`洋上気象・${timelineMode}時間予報`;$('marine-timeline-title').textContent=history?'海象・過去12時間のモデル値':`海象・${timelineMode}時間予報`;if(latestWeather)renderWeatherHours(latestWeather);if(latestMarine)renderMarineHours(latestMarine);});
renderAnalysisInfo();
$('timeline').value=timelineMode;$('timeline').dispatchEvent(new Event('change'));
$('city').addEventListener('change',()=>{try{localStorage.setItem('umibiyori-area',$('city').value);}catch{}load();});$('refresh').addEventListener('click',load);setupAreas(cities).finally(()=>{load();showBulletins();});
