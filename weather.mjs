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

// 標準＝飛行のたびに確認する情報、計画による＝飛行計画の高度で要否が変わる情報、詳細＝標準で気になる点があるときに掘り下げる情報。
// 区分はFAA Aviation Weather Handbook 3.3.1.1のStandard Briefingの項目を参考にCAVOKが決めたもので、日本の法令上の区分ではない。
export const analysisLevels={
 standard:{label:'標準',description:'飛行高度に関係なく、飛行のたびに確認する情報。実況、悪天、経路と空港の予報を一通りつかむ。'},
 plan:{label:'計画による',description:'飛行計画の高度によって、使うかどうかが決まる情報。計画高度が当てはまるときは標準と同じように確認する。'},
 detail:{label:'詳細',description:'標準の情報で気になる点があるときや、悪天の原因、高度、時間帯を絞り込むときに使う情報。'}
};
// 航空気象の解析に使う情報。解析の手順の順に並べる。kindがあるものは収集済みデータ、ないものは提供元で見る資料。
const AIRINFO='https://www.data.jma.go.jp/airinfo/';
export const analysisGroups=[
 {id:'observe',label:'1. 実況をつかむ',items:[
  {name:'METAR/SPECI',level:'standard',how:'出発・到着・代替空港の今の状態を最初に確かめる。SPECIは急な変化があったときの臨時の報告。',use:'空港の風、視程、雲底、天気、気温と露点',update:'随時',kind:'aviation-metar',url:'https://aviationweather.gov/data/metar/',provider:'米国AWC'},
  {name:'地上天気図',level:'standard',how:'どの高・低気圧や前線が飛行に影響するかをつかみ、他の資料を読む前提にする。',use:'高・低気圧と前線の位置と動き',update:'図により異なる',url:'https://www.jma.go.jp/bosai/weather_map/',provider:'気象庁'},
  {name:'気象衛星ひまわり',level:'standard',how:'天気図の前線や低気圧と雲域を重ね、発達や移動の速さを見る。空港の間の空白も補える。',use:'雲の広がりと移り変わり',update:'随時',url:'https://www.jma.go.jp/bosai/map.html#contents=himawari',provider:'気象庁'},
  {name:'レーダー・降水ナウキャスト',level:'standard',how:'経路と空港の周りの強い降水や雷を、避ける範囲として確かめる。',use:'降水の強さと動き、雷',update:'随時',url:'https://www.jma.go.jp/bosai/nowc/',provider:'気象庁'}]},
 {id:'upper',label:'2. 上空の構造を読む',items:[
  {name:'高層天気図',level:'detail',how:'悪天の原因を調べるときに使う。300hPaでジェット気流、500hPaで谷と寒気、700hPaと850hPaで湿りと前線を見る。計画高度に近い気圧面を重点的に見る。',use:'200〜850hPaの実況。ジェット気流、気圧の谷、寒気、湿り',update:'図により異なる',url:'https://www.jma.go.jp/bosai/numericmap/#type=upper',provider:'気象庁'},
  {name:'数値予報天気図',level:'detail',how:'高層天気図で見つけた谷や前線が、飛行時刻にどこまで動くかを追う。出発がまだ先のときにも使う。',use:'上空と地上の予想（最大72時間先）',update:'図により異なる',url:'https://www.jma.go.jp/bosai/numericmap/#type=nwp',provider:'気象庁'}]},
 {id:'hazard',label:'3. 悪天域を高度つきで特定する',items:[
  {name:'国内悪天予想図 FBJP',level:'standard',how:'経路上の悪天の場所、高度、要因を1枚でつかむ。対象時刻が飛行時刻に合う図を選び、悪天の高度が計画高度に重なるかを見る。',use:'並以上の乱気流・着氷、雷電、山岳波、霧、ジェット軸',update:'1日4回',url:AIRINFO+'data/awfo_fbjp.html',provider:'気象庁'},
  {name:'国内航空路予想断面図 FXJP106・112',level:'plan',how:'航空路を巡航する計画のときに使う。計画高度の風と気温を確かめ、鉛直シアーや湿りから揺れや着氷を避けやすい高度を探す。',use:'石垣〜札幌の断面で見る風、鉛直シアー、気温、湿り、圏界面',update:'3時間ごと（自動作成）',url:AIRINFO+'awfo_fxjp106/awfo_fxjp106.html',provider:'気象庁'},
  {name:'下層悪天予想図',level:'plan',how:'約15,000ft以下を飛ぶ計画のときに使う。計画高度と雲底・雲頂、0℃線を比べ、地域全体の悪天の移り変わりを大まかにつかむ。',use:'地上〜約15,000ftの視程、雲底・雲頂、乱気流、発雷、0℃線',update:'3時間ごと（自動作成）',url:AIRINFO+'data/awfo_low-level_sigwx.html',provider:'気象庁'},
  {name:'下層悪天予想図（詳細版）',level:'plan',how:'低い高度を飛ぶ計画で、下層悪天予想図に気になる時間や場所があるときに使う。より狭い範囲と1時間間隔で絞り込む。',use:'下層の悪天を9時間先まで1時間間隔で確認',update:'3時間ごと（自動作成）',url:AIRINFO+'data/awfo_low-level_detailed-sigwx.html',provider:'気象庁'},
  {name:'国内悪天12時間予想図 FBJP112〜412',level:'detail',how:'国内悪天予想図で気になった区域について、鉛直シアーの強さや着氷域を地域別の図で確かめる。',use:'ジェット軸、鉛直シアー、積乱雲、着氷域、0℃線、雲量',update:'3時間ごと（自動作成）',url:AIRINFO+'awfo_fbjp112/awfo_fbjp112.html',provider:'気象庁'}]},
 {id:'aerodrome',label:'4. 空港の予報を時刻に当てはめる',items:[
  {name:'TAF',level:'standard',how:'出発・到着予定時刻に合わせて読む。BECMG・FM・TEMPOによる変化が時刻の前後にかからないかも見る。',use:'出発・到着時刻前後の雲底、視程、風、天気',update:'随時',kind:'aviation-taf',url:'https://aviationweather.gov/data/taf/',provider:'米国AWC'}]},
 {id:'verify',label:'5. 実況で答え合わせをする',items:[
  {name:'国際SIGMET',level:'standard',how:'飛行に重大な影響のある悪天。経路、高度、有効時間が重なるかを優先して確かめる。',use:'発表中の激しい乱気流・着氷、雷雲、火山灰、台風',update:'随時',kind:'aviation-isigmet',url:AIRINFO+'data/awfo_sigmet.html',provider:'気象庁（自動収集は米国AWCから）'},
  {name:'航空機からの報告 PIREP・AIREP',level:'standard',how:'予想された悪天が実際に起きているかを確かめる。報告がなくても安全とは限らない。',use:'実際に遭遇した乱気流、着氷、風。日本付近の報告は少ない',update:'随時',url:'https://aviationweather.gov/data/pirep/',provider:'米国AWC'}]},
 {id:'criteria',label:'判断の目安',items:[
  {name:'FAA Aviation Weather Handbook',level:'detail',how:'乱気流、着氷、霧などの起こりやすさを、気温や風の数値から考えるときに参照する。米国の資料。',use:'現象ごとの仕組みと数値の目安',update:'28B版',url:'https://www.faa.gov/sites/faa.gov/files/FAA-H-8083-28B.pdf',provider:'FAA'},
  {name:'ICAO PANS-MET（Doc 10157）',level:'detail',how:'ウインドシアーや乱気流の報告値が、どの強さに当たるかを確かめるときに参照する。',use:'低層ウインドシアーの警報と乱気流（EDR）の基準',update:'2025年 初版',url:'https://amc.namem.gov.mn/wp-content/uploads/ICAO1/PANS-MET%20(Doc10157)-2025.pdf',provider:'モンゴル気象機関の掲載版'}]}
];
export function analysisState(item,metas){
 if(!item.kind)return '提供元で確認';
 const meta=metas?.[item.kind];return meta?`自動収集：${sourceState(meta)}`:'自動収集：状態不明';
}
