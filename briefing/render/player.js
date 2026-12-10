// Deterministic briefing player: the renderer calls briefing.seek(t) per frame.
(function(){
const C=window.Cesium;
const $=id=>document.getElementById(id);
const TRANSITION=2.0;
let data,viewer,targets=[],sigmetEntities={};

function rect(points,pad,minSpan){
 let s=90,n=-90,w=180,e=-180;
 for(const [lat,lon] of points){s=Math.min(s,lat);n=Math.max(n,lat);w=Math.min(w,lon);e=Math.max(e,lon);}
 const dLat=Math.max(minSpan,(n-s)*(1+pad)),dLon=Math.max(minSpan,(e-w)*(1+pad));
 const cLat=(s+n)/2,cLon=(w+e)/2;
 // Leave room for the data panel on the right: shift the view east.
 return C.Rectangle.fromDegrees(cLon-dLon/2,cLat-dLat/2,cLon+dLon*0.95,cLat+dLat/2);
}
function focusRect(focus){
 if(focus==='airport:departure'||focus==='airport:arrival'){const a=data.airports[focus.split(':')[1]];return rect([[a.lat,a.lon]],0,1.0);}
 if(focus==='sea'&&data.sea)return rect([[data.sea.lat,data.sea.lon]],0,2.0);
 const s=data.sigmets.find(x=>x.id===focus);
 if(s&&s.coords.length)return rect(s.coords.concat(data.corners),0.15,1.5);
 return rect(data.route,0.35,1.5);
}
function cameraFor(r){
 const p=C.Cartographic.fromCartesian(viewer.camera.getRectangleCameraCoordinates(r));
 return {lon:p.longitude,lat:p.latitude,h:p.height};
}
const ease=u=>u<.5?2*u*u:1-Math.pow(-2*u+2,2)/2;
function cameraAt(t){
 const i=data.scenes.findIndex(s=>t<s.end);
 const idx=i<0?data.scenes.length-1:i,scene=data.scenes[idx],to=targets[idx],from=targets[Math.max(0,idx-1)];
 const local=t-scene.start;
 let lon=to.lon,lat=to.lat,h=to.h;
 if(idx>0&&local<TRANSITION){const u=ease(Math.max(0,local)/TRANSITION);lon=from.lon+(to.lon-from.lon)*u;lat=from.lat+(to.lat-from.lat)*u;
  const top=Math.max(from.h,to.h)*1.25;h=u<.5?from.h+(top-from.h)*ease(u*2):top+(to.h-top)*ease((u-.5)*2);}
 const moving=idx>0&&local<TRANSITION;
 return {idx,moving,position:C.Cartesian3.fromRadians(lon,lat,h)};
}
function fmtPanel(scene){
 const panel=$('panel');panel.replaceChildren();
 if(!scene.refs.length){panel.style.display='none';return;}
 panel.style.display='block';
 for(const id of scene.refs){const f=data.facts[id];if(!f)continue;
  const h=document.createElement('h3');h.textContent=[f.type,f.station||f.name||'',f.time_jst||f.valid||''].filter(Boolean).join('  ');panel.append(h);
  const pre=document.createElement('pre');
  if(f.raw){pre.textContent=f.raw;}else{pre.className='na';pre.textContent=f.note||'データなし';}
  panel.append(pre);
  if(f.raw&&f.note){const note=document.createElement('pre');note.className='na';note.textContent=f.note;panel.append(note);}
 }
}
async function settle(){
 for(let i=0;i<100;i++){viewer.render();if(viewer.scene.globe.tilesLoaded)break;await new Promise(r=>setTimeout(r,50));}
 viewer.render();
}
let shown=-1,lastKey=null;
async function seek(t){
 const cam=cameraAt(t);
 viewer.camera.setView({destination:cam.position,orientation:{heading:0,pitch:-C.Math.PI_OVER_TWO,roll:0}});
 const scene=data.scenes[cam.idx];
 if(shown!==cam.idx){shown=cam.idx;$('scene').textContent=scene.title;$('caption').textContent=scene.narration;fmtPanel(scene);
  for(const [id,e] of Object.entries(sigmetEntities))e.polygon.material=C.Color.fromCssColorString('#e5484d').withAlpha(id===scene.focus?.45:.22);}
 const second=Math.floor(t);
 $('progress').style.width=(Math.min(1,second/data.duration)*100).toFixed(2)+'%';
 const key=cam.moving?null:`${cam.idx}:${second}`;
 // Identical consecutive frames are reused by the renderer without drawing again.
 if(key&&key===lastKey)return key;
 lastKey=key;
 await settle();
 return key;
}
async function init(){
 const job=new URLSearchParams(location.search).get('job');
 data=await (await fetch(`/render/jobs/${encodeURIComponent(job)}/timeline.json`)).json();
 C.Ion.defaultAccessToken=undefined;
 viewer=new C.Viewer('map',{baseLayer:C.ImageryLayer.fromProviderAsync(C.TileMapServiceImageryProvider.fromUrl(C.buildModuleUrl('Assets/Textures/NaturalEarthII'))),
  terrainProvider:new C.EllipsoidTerrainProvider(),animation:false,timeline:false,geocoder:false,baseLayerPicker:false,homeButton:false,fullscreenButton:false,
  navigationHelpButton:false,sceneModePicker:false,selectionIndicator:false,infoBox:false,requestRenderMode:true,useDefaultRenderLoop:false,
  contextOptions:{webgl:{preserveDrawingBuffer:true}}});
 if(data.gsi_tiles)viewer.imageryLayers.addImageryProvider(new C.UrlTemplateImageryProvider({url:'https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png',minimumLevel:5,maximumLevel:14,
  rectangle:C.Rectangle.fromDegrees(122,20,154,46)}));
 viewer.scene.globe.baseColor=C.Color.fromCssColorString('#16324a');
 viewer.entities.add({polyline:{positions:data.route.map(p=>C.Cartesian3.fromDegrees(p[1],p[0])),width:4,material:C.Color.fromCssColorString('#ffd166'),clampToGround:false}});
 for(const s of data.sigmets){if(s.coords.length<3)continue;
  sigmetEntities[s.id]=viewer.entities.add({polygon:{hierarchy:C.Cartesian3.fromDegreesArray(s.coords.flatMap(c=>[c[1],c[0]])),material:C.Color.fromCssColorString('#e5484d').withAlpha(.22),outline:true,outlineColor:C.Color.fromCssColorString('#e5484d')}});}
 for(const role of ['departure','arrival']){const a=data.airports[role];
  viewer.entities.add({position:C.Cartesian3.fromDegrees(a.lon,a.lat),point:{pixelSize:12,color:C.Color.WHITE,outlineColor:C.Color.BLACK,outlineWidth:2},
   label:{text:a.icao,font:'bold 20px sans-serif',pixelOffset:new C.Cartesian2(0,-22),showBackground:true,backgroundColor:C.Color.fromCssColorString('#0b1d2a').withAlpha(.8)}});}
 for(const w of data.waypoints)viewer.entities.add({position:C.Cartesian3.fromDegrees(w.lon,w.lat),point:{pixelSize:7,color:C.Color.fromCssColorString('#ffd166')},label:{text:w.name,font:'14px sans-serif',pixelOffset:new C.Cartesian2(0,-16)}});
 if(data.sea)viewer.entities.add({position:C.Cartesian3.fromDegrees(data.sea.lon,data.sea.lat),point:{pixelSize:10,color:C.Color.fromCssColorString('#4eafbd')},label:{text:data.sea.name,font:'16px sans-serif',pixelOffset:new C.Cartesian2(0,-18),showBackground:true}});
 targets=data.scenes.map(s=>cameraFor(focusRect(s.focus)));
 $('flight').textContent=`${data.airports.departure.icao} → ${data.airports.arrival.icao}`+(data.etd?`  ETD ${data.etd}`:'');
 $('times').textContent=`データ収集 ${data.collected_at_jst}　作成 ${data.generated_at_jst}`;
 $('credits').textContent=data.credits.join(' / ');
 $('ai-note').textContent=data.ai_written?'原稿はAI生成です。':'原稿は定型文から自動作成しています。';
 return {duration:data.duration};
}
window.briefing={ready:init(),seek};
})();
