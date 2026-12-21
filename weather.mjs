export const cities = {
 tokyo:{name:'相模湾沖',lat:35.0,lon:139.4},sapporo:{name:'石狩湾沖',lat:43.5,lon:141.0},sendai:{name:'三陸沖',lat:38.5,lon:142.5},nagoya:{name:'遠州灘',lat:34.3,lon:137.5},osaka:{name:'紀伊水道沖',lat:33.5,lon:135.0},hiroshima:{name:'土佐湾沖',lat:33.0,lon:133.5},fukuoka:{name:'玄界灘',lat:34.0,lon:130.0},naha:{name:'沖縄本島沖',lat:26.0,lon:127.0}
};
function apiURL(kind, city){const area=Object.keys(cities).find(key=>cities[key]===city);if(!area)throw Error('Unknown area');return `/api/v1/${kind}?area=${encodeURIComponent(city.apiArea||area)}`;}
export function marineURL(city){return apiURL('marine',city);}
export function describe(code,day=true){
 if(code===0)return [day?'☀':'☾',day?'晴れ':'快晴'];
 if([1,2].includes(code))return ['⛅','晴れ時々くもり'];
 if(code===3)return ['☁','くもり'];
 if([45,48].includes(code))return ['≋','霧'];
 if([71,73,75,77,85,86].includes(code))return ['❄','雪'];
 if([95,96,99].includes(code))return ['ϟ','雷雨'];
 if([51,53,55,56,57,61,63,65,66,67,80,81,82].includes(code))return ['☂','雨'];
 return ['—','不明'];
}
export function forecastURL(city){return apiURL('weather',city);}
export function validate(data){if(!data?.current||!Number.isFinite(data.current.temperature_2m)||!Array.isArray(data.hourly?.time)||data.hourly.time.length<24||!Array.isArray(data.daily?.time)||data.daily.time.length!==7)throw Error('予報データの形式が正しくありません。');return data;}

export function hourlyIndices(times,mode,now=Date.now()){
 const history=mode==='history',start=history?now-12*3600000:now,end=history?now:now+Number(mode)*3600000;
 if(!history&&!['24','36'].includes(mode))throw Error('Unknown time window');
 return times.flatMap((t,i)=>{const when=Date.parse(t+'+09:00');return (history?when>=start&&when<=end:when>start&&when<=end)?[i]:[];});
}

// 収集データの一覧を、運航前に確認する順（実況→予報→悪天→参考）で分ける。
export const sourceGroups=[
 {id:'observation',label:'実況',kinds:['aviation-metar']},
 {id:'forecast',label:'予報',kinds:['aviation-taf','weather','marine']},
 {id:'hazard',label:'悪天・海上・台風の情報',kinds:['aviation-isigmet','jma-marine-bulletins','jma-typhoon-bulletins']},
 {id:'reference',label:'解析・海底地形',kinds:['sst-analysis','bathymetry','bathymetry-base']}
];
export function groupSources(kinds){
 const known=new Set(sourceGroups.flatMap(g=>g.kinds)),present=new Set(kinds);
 const groups=sourceGroups.map(g=>({...g,kinds:g.kinds.filter(k=>present.has(k))}));
 groups.push({id:'other',label:'その他',kinds:[...present].filter(k=>!known.has(k)).sort()});
 return groups.filter(g=>g.kinds.length);
}
export function sourceState(meta){return meta.available===false?'未取得':meta.stale?'古いデータ':meta.last_collection_failed?'更新失敗・前回値':'取得済み';}
