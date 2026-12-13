/* Общий JS терминала: настройки, опрос /api/state, фрагменты, drawer.
   Все привязки и обновления DOM безвредны на страницах, где нет нужных блоков. */
/* ================= состояние и утилиты ================= */
const DEF={horizon:15,metric:'ytm',budget:100000,account:'iis',minturn:5,spread:.01,commission:.05,
           mode:'ytm',rungs:0,interval:30,q:'',sort:'ytm',dir:'desc',watch:false};
const IS_CORP=document.body.dataset.page==='corp';
const IS_CRYPTO=document.body.dataset.page==='crypto';
const IS_SIGNAL=document.body.dataset.page==='signal';
const SETTINGS_KEY=IS_CORP?'kz.settings.corp':'kz.settings';
function pageDef(){return Object.assign({},DEF,{horizon:IS_CORP?3:15});}
let S=Object.assign({},pageDef(),JSON.parse(localStorage.getItem(SETTINGS_KEY)||'{}'));
// Миграция: старый сохранённый порог 0.5% недостижим при новых демо-комиссиях.
if(S.spread===0.5) S.spread=0.01;
let paused=false, sound=localStorage.getItem('kz.sound')!=='0', lastEvent=0, timer=null, busy=false, sel=new Set();
const CURVE_TOP=10, LAST={ofz:null,corp:null,signal:null,signalHeartbeat:null}, curveCfg={};

const $=s=>document.querySelector(s), $$=s=>[...document.querySelectorAll(s)];
const has=s=>!!$(s);
const setTxt=(s,v)=>{const e=$(s);if(e)e.textContent=v;};
const setHtml=(s,v)=>{const e=$(s);if(e)e.innerHTML=v;};
const setVal=(s,v)=>{const e=$(s);if(e)e.value=v;};
const setAttr=(s,k,v)=>{const e=$(s);if(e)e.setAttribute(k,v);};
const toggle=(s,c,v)=>{const e=$(s);if(e)e.classList.toggle(c,v);};
const on=(s,ev,fn)=>{const e=$(s);if(e)e.addEventListener(ev,fn);};
const nf=n=>Number(n).toLocaleString('ru-RU',{maximumFractionDigits:0});
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function qs(){const p=new URLSearchParams({horizon:S.horizon,metric:S.metric,budget:S.budget,account:S.account,
  minturn:S.minturn,spread:S.spread,commission:S.commission,mode:S.mode,rungs:S.rungs,q:S.q,sort:S.sort,dir:S.dir,watch:S.watch?1:0});return p.toString();}
function save(){localStorage.setItem(SETTINGS_KEY,JSON.stringify(S));}
/* ================= кривая доходности: топ-10 и ручной набор ================= */
function curvePage(){return document.body.dataset.page==='corp'?'corp':'ofz';}
function curveTable(){return curvePage()==='corp'?'#corp-table':'#ofz-table';}
function curveBox(){return curvePage()==='corp'?'#corp-curve-box':'#curve-box';}
function curveCount(){return curvePage()==='corp'?'#corp-curve-cnt':'#curve-cnt';}
function cfgCurve(){
  const k=curvePage();
  if(!curveCfg[k]){
    let raw=null;
    try{raw=JSON.parse(localStorage.getItem('kz.curve.'+k)||'null');}catch(e){}
    curveCfg[k]=raw&&Array.isArray(raw.ids)
      ?{custom:!!raw.custom,ids:raw.ids.map(String)}
      :{custom:false,ids:[]};
  }
  return curveCfg[k];
}
function saveCurve(){localStorage.setItem('kz.curve.'+curvePage(),JSON.stringify(cfgCurve()));}
function curveSource(){
  const s=curvePage()==='corp'?LAST.corp:LAST.ofz;
  return s&&Array.isArray(s.curve)?s.curve:[];
}
function plausibleCurve(p){return p&&p.y>0&&p.y<=100&&p.x>0;}
function autoCurveIds(){
  const corp=curvePage()==='corp';
  const map=new Map(curveSource().filter(plausibleCurve).map(p=>[p.secid,p]));
  // Для корпоратов авто-кривая не должна состоять из distressed-выпусков
  // с YTM 50%+: они остаются в таблице и добавляются в кривую вручную.
  const ok=p=>p&&(!corp||p.y<50);
  const rows=$$(`${curveTable()} tbody tr.row[data-secid]`).filter(r=>ok(map.get(r.dataset.secid)));
  if(rows.length)return rows.slice(0,CURVE_TOP).map(r=>r.dataset.secid);
  const pool=[...map.values()].filter(ok);
  const fallback=pool.length?pool:[...map.values()];
  return fallback.sort((a,b)=>b.y-a.y).slice(0,CURVE_TOP).map(p=>p.secid);
}
function activeCurveIds(){const c=cfgCurve();return c.custom?c.ids.slice():autoCurveIds();}
function setCurveIds(ids,custom=true){const c=cfgCurve();c.ids=ids.map(String);c.custom=custom;saveCurve();}
function resetCurve(){
  const k=curvePage();curveCfg[k]={custom:false,ids:[]};localStorage.removeItem('kz.curve.'+k);
  applyCurveView();toast('Кривая: автоматический топ-10','info');
}
function decorateCurveTable(){
  const T=curveTable();if(!has(T))return;
  const head=$(`${T} thead tr`);
  if(head&&!head.querySelector('th.c-curve')){
    const th=document.createElement('th');th.className='c-curve';th.title='В кривой доходности';th.textContent='Кривая';
    const star=head.querySelector('th.c-star');if(star)star.after(th);else head.prepend(th);
  }
  $$(`${T} tbody tr.row[data-secid]`).forEach(tr=>{
    if(tr.querySelector('td.c-curve'))return;
    const td=document.createElement('td');td.className='c-curve';
    const b=document.createElement('button');b.className='curve-btn';b.dataset.curve=tr.dataset.secid;
    b.title='Добавить в кривую';b.setAttribute('aria-label','Кривая доходности');b.textContent='◉';
    td.appendChild(b);const star=tr.querySelector('td.c-star');if(star)star.after(td);else tr.prepend(td);
  });
}
function syncCurveTable(ids){
  const set=new Set(ids);
  $$(`${curveTable()} tbody tr.row[data-secid]`).forEach(tr=>{
    const on=set.has(tr.dataset.secid);tr.classList.toggle('in-curve',on);
    const b=tr.querySelector('.curve-btn');if(b){b.classList.toggle('on',on);b.title=on?'Убрать из кривой':'Добавить в кривую';}
  });
}
function paintCorpTape(){
  if(!has('#tape-corp'))return;
  const src=(LAST.corp&&Array.isArray(LAST.corp.curve)?LAST.corp.curve:[]).filter(plausibleCurve);
  const items=src.slice(0,14).map(c=>{
    const cls=c.y>=18?'up':c.y>=15?'flat':'down';
    return `<span><i>${esc(c.name)}</i><b class="${cls}">${c.y.toFixed(2)}%</b> `+
           `<span class="dim">${c.price.toFixed(1)}% · ${c.x.toFixed(1)}л</span></span>`;});
  setHtml('#tape-corp',(items.join('')+items.join(''))||'<span class="dim">загрузка котировок…</span>');
}
function applyCurveView(){
  const src=curveSource(),isCorp=curvePage()==='corp';
  if(!src.length){
    // Кривая может быть пуста (например, до начала торгов), но список пар
    // для spread-оповещений на /crypto должен заполняться всегда.
    fillTargets(isCorp?{symbols:[]}:(LAST.ofz||{symbols:[]}),[]);
    return;
  }
  decorateCurveTable();
  const ids=activeCurveIds(),map=new Map(src.map(p=>[p.secid,p]));
  const pts=ids.map(id=>map.get(id)).filter(Boolean).sort((a,b)=>a.x-b.x);
  syncCurveTable(pts.map(p=>p.secid));
  paintCorpTape();
  const c=cfgCurve();
  drawCurve(pts,curveBox(),isCorp?'corp':'ofz');
  setTxt(curveCount(),c.custom?`${pts.length} в кривой`
    :`топ-${pts.length}${isCorp?' · YTM < 50%':''}`);
  const rb=$(isCorp?'#corp-curve-reset':'#curve-reset');if(rb)rb.classList.toggle('pri',c.custom);
  fillTargets(isCorp?{symbols:[]}:(LAST.ofz||{symbols:[]}),pts);
}
function toast(msg,kind='info',undo){
  const box=$('#toasts'); if(!box)return;
  const t=document.createElement('div');t.className='toast '+kind;t.innerHTML='<span>'+esc(msg)+'</span>';
  if(undo){const b=document.createElement('button');b.textContent='Отменить';b.onclick=()=>{undo();t.remove();};t.appendChild(b);}
  box.appendChild(t);setTimeout(()=>{t.style.opacity='0';t.style.transform='translateX(30px)';setTimeout(()=>t.remove(),300);},undo?7000:4200);
}
/* звук: короткий сигнал только на значимое событие */
let actx=null;
function chime(kind){ if(!sound)return; try{ actx=actx||new (window.AudioContext||window.webkitAudioContext)();
  const o=actx.createOscillator(),g=actx.createGain();o.type='sine';
  o.frequency.value=kind==='ok'?880:kind==='warn'?520:660;
  g.gain.setValueAtTime(0.0001,actx.currentTime);g.gain.exponentialRampToValueAtTime(.06,actx.currentTime+.02);
  g.gain.exponentialRampToValueAtTime(.0001,actx.currentTime+.45);
  o.connect(g);g.connect(actx.destination);o.start();o.stop(actx.currentTime+.46);}catch(e){} }
/* ================= обмен с сервером ================= */
async function swap(url,target){
  const box=$(target); if(!box)return;
  if(window.htmx){
    try { await htmx.ajax('GET',url,{target:target,swap:'innerHTML'}); return; }
    catch(e) { /* CDN или htmx недоступен — падаем на обычный fetch */ }
  }
  const r=await fetch(url);
  if(!r.ok) throw new Error('HTTP '+r.status+' для '+url);
  box.innerHTML=await r.text();
}
async function tick(force){
  if(busy||(paused&&!force))return; busy=true;
  try{
    const isCorp=document.body.dataset.page==='corp';
    const st=await (await fetch('/api/state?'+qs())).json();
    // Корп. лента есть на всех страницах: данные берём всегда, но боковые
    // панели ОФЗ продолжают питаться только /api/state.
    const corpSt=await (await fetch('/api/corp/state?'+qs())).json();
    LAST.corp=corpSt;
    let cryptoSp=null;
    if(IS_CRYPTO){
      try{cryptoSp=await (await fetch('/api/crypto/spreads',{cache:'no-store'})).json();}
      catch(e){cryptoSp=null;}
    }
    paint(st,isCorp?corpSt:null,cryptoSp);
    const targets=[
      [isCorp?'/frag/corp?'+qs():'/frag/ofz?'+qs(),isCorp?'#corp-table':'#ofz-table'],
      ['/frag/crypto?'+qs(),'#crypto-table'],
      [isCorp?'/frag/corp_calc?'+qs():'/frag/calc?'+qs(),'#calc-box'],
      [isCorp?'/frag/corp_ladder?'+qs():'/frag/ladder?'+qs(),'#ladder-box']
    ].filter(([,t])=>has(t));
    await Promise.all(targets.map(([u,t])=>swap(u,t)));
    bindTable();
    applyCurveView();
  }catch(e){ toast('Ошибка обновления: '+e.message,'err'); }
  finally{ busy=false; }
}
function restart(){ clearInterval(timer); timer=setInterval(tick,S.interval*1000); }
/* ================= отрисовка ================= */
function spark(id,arr,c1,c2){
  const el=$(id); if(!el)return;
  if(!arr||arr.length<2){el.innerHTML='';return;}
  const mn=Math.min(...arr),mx=Math.max(...arr),rg=(mx-mn)||1;
  const pts=arr.map((v,i)=>[i/(arr.length-1)*200,36-((v-mn)/rg)*30-3]);
  const d=pts.map((p,i)=>(i?'L':'M')+p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' ');
  el.innerHTML=`<defs><linearGradient id="g${id}" x1="0" y1="0" x2="1" y2="0">
    <stop offset="0" stop-color="${c1}"/><stop offset="1" stop-color="${c2}"/></linearGradient></defs>
    <path d="${d} L200 38 L0 38 Z" fill="url(#g${id})" opacity=".14"/>
    <path d="${d}" fill="none" stroke="url(#g${id})" stroke-width="1.8" stroke-linejoin="round"/>`;
}
function setHeaderStatus(live,text){
  const status=$('#status'); if(status)status.className='status'+(live?'':' demo')+(paused?' paused':'');
  setTxt('#status-t',paused?'пауза':text);
}
function paint(st,corpSt,cryptoSp){
  LAST.ofz=st; if(corpSt)LAST.corp=corpSt;
  /* Статус в шапке — по разделу страницы. Глобальный ST.mode становится
     demo при сбое любого рынка и на /crypto ошибочно показывал бы демо,
     даже когда крипто-котировки живые (и наоборот). */
  let live=st.mode==='live';
  let statusText=live?'живые данные':'демо-данные';
  if(IS_CRYPTO){live=!st.crypto_error;statusText=live?'крипта · live':'крипта · демо';}
  else if(IS_CORP&&corpSt){live=!corpSt.corp_error;statusText=live?'корп. · live':'корп. · демо';}
  else if(document.body.dataset.page==='ofz'){live=!st.ofz_error;statusText=live?'ОФЗ · live':'ОФЗ · демо';}
  else if(IS_SIGNAL){
    const sf=LAST.signal||{};
    const sig=sf.status||'unknown';
    const hbError=!!(LAST.signalHeartbeat&&LAST.signalHeartbeat.status==='error');
    live=sig==='ok'&&!hbError;
    statusText=sig==='ok'?(hbError?'сигнал · ошибка обновления':'сигнал · live')
      :sig==='stale'?'сигнал · устарел':sig==='error'?'сигнал · ошибка':'сигнал · ожидание';
  }
  setHeaderStatus(live,statusText);
  const so=$('#src-ofz'), sc=$('#src-crypto');
  if(so){so.textContent='ОФЗ: '+(st.ofz_error?'посевные данные':'Мосбиржа ISS · TQOB');so.className='badge '+(st.ofz_error?'warn':'ok');}
  if(sc){sc.textContent='Крипта: '+(st.crypto_error?'посевные данные':st.exchanges.join(', '));sc.className='badge '+(st.crypto_error?'warn':'ok');}
  if(IS_CRYPTO)setTxt('#cr-asof','обновлено '+String(st.updated||'—').replace('T',' '));
  if(corpSt){const sco=$('#src-corp');
    if(sco){sco.textContent='Корп.: '+(corpSt.corp_error?'посевные данные':'Мосбиржа ISS · TQCB');
      sco.className='badge '+(corpSt.corp_error?'warn':'ok');}
    setTxt('#corp-cnt',corpSt.counts.shown+' / '+corpSt.counts.bonds);}
  setTxt('#foot-src','обновлено '+st.updated.replace('T',' ')+' · циклов '+st.cycles);
  if(has('#kpis')){
    setTxt('#ofz-cnt',st.counts.shown+' / '+st.counts.bonds);
    setTxt('#cr-cnt',st.counts.opps+' возможностей');
    const L=st.leader;
    if(L){
      setTxt('#kpi-lead',L.name.replace('ОФЗ ',''));
      setTxt('#kpi-lead-s',L.maturity+' · '+L.years.toFixed(1)+' лет');
      setTxt('#kpi-lead-p',L.price.toFixed(2)+'%');
      setHtml('#kpi-ytm',L.ytm.toFixed(2)+'<small>%</small>');
      setTxt('#kpi-ytm-d','купон '+L.coupon_pct.toFixed(2)+'%');
      setHtml('#kpi-disc',L.discount.toFixed(1)+'<small>%</small>');
      setTxt('#kpi-disc-g','+'+((100/L.price-1)*100).toFixed(0)+'% к номиналу');
    }
    spark('#sp-lead',st.hist_ytm,'#f5b544','#ff3d81');
    const B=st.best_spread;
    if(B){ setHtml('#kpi-spread',B.net.toFixed(3)+'<small>%</small>');
      setTxt('#kpi-spread-r',B.symbol+' '+B.buy+'→'+B.sell);
      setTxt('#kpi-opps',st.counts.opps+' выше порога'); }
    spark('#sp-spread',st.hist_spread,'#22d3ee','#a3e635');
    /* ближайший купон среди наблюдаемых/ликвидных */
    const near=(st.watchlist.length?st.watchlist:[]).concat(L?[L]:[]).filter(b=>b.days_to_coupon>=0)
              .sort((a,b)=>a.days_to_coupon-b.days_to_coupon)[0];
    if(near){ setHtml('#kpi-coupon',near.days_to_coupon+'<small>дн</small>');
      setTxt('#kpi-coupon-n',near.name); setTxt('#kpi-coupon-a',near.coupon.toFixed(2)+' ₽/шт'); }
  }
  let watch,names,alerts,feedEvents;
  if(IS_SIGNAL){
    // Paper-сигнал: боковые панели строятся только по опубликованному сигнальному
    // срезу. События /api/state здесь не показываем, чтобы не подмешивать ОФЗ.
    renderSignalSide();
    feedEvents=[];
  }else if(IS_CRYPTO){
    // На странице крипты боковые панели не должны показывать выпуски ОФЗ:
    // список Observations строим по парам, для которых созданы spread-алерты.
    watch=cryptoWatch(st,cryptoSp);
    names=new Map((st.symbols||[]).map(s=>[s,s]));
    alerts=(st.alerts||[]).filter(a=>a.kind==='spread'&&names.has(a.target));
    feedEvents=(st.events||[]).filter(cryptoEvent);
    renderCryptoWatch(watch);
  }else{
    watch=corpSt?corpSt.watchlist:st.watchlist;
    names=corpSt
      ?new Map(corpSt.curve.map(c=>[c.secid,c.name]))
      :new Map((LAST.ofz&&LAST.ofz.curve||[]).map(c=>[c.secid,c.name]));
    alerts=corpSt?corpSt.alerts:(st.alerts||[]).filter(a=>a.kind==='spread'||!/^RU000/.test(String(a.target)));
    feedEvents=corpSt?corpSt.events:(st.events||[]).filter(e=>{
      const m=e.msg||'';if(/RU000/.test(m))return false;
      return e.kind!=='alert'||/ОФЗ|SU\d/.test(m);});
    renderWatch(watch);
  }
  if(!IS_SIGNAL){ renderAlerts(alerts,names); renderEvents(feedEvents); }
  /* Ленты в шапке общие для всех страниц: ОФЗ/спред, крипта и корп.
     На /signal они не подменяются сигнальным срезом — он живёт только в теле
     страницы и боковых панелях. */
  const B=st.best_spread;
  const items=st.curve.slice(0,14).map(c=>{
    const cls=c.y>=16.5?'up':c.y>=15.5?'flat':'down';
    return `<span><i>${esc(c.name)}</i><b class="${cls}">${c.y.toFixed(2)}%</b> <span class="dim">${c.price.toFixed(1)}%</span></span>`;});
  if(B) items.unshift(`<span><i>${esc(B.symbol)}</i><b class="${B.net>=S.spread?'up':'flat'}">${B.net.toFixed(3)}%</b> <span class="dim">${B.buy}→${B.sell}</span></span>`);
  setHtml('#tape',(items.join('')+items.join(''))||'<span class="dim">загрузка котировок…</span>');
  /* вторая лента: основные монеты и топ альтов */
  const fmtPrice=v=>{const p=Number(v)||0;
    return p>=1000?p.toLocaleString('ru-RU',{maximumFractionDigits:0})
      :p>=1?p.toFixed(3).replace(/0+$/,'').replace(/\.$/,'')
      :p.toFixed(4);};
  const citems=(st.crypto_tape||[]).map(x=>{
    const ch=Number(x.change)||0, cls=ch>0?'up':ch<0?'down':'flat';
    const grp=x.group==='major'?'<span class="tape-grp">осн</span>':'<span class="tape-grp">альт</span>';
    return `<span>${grp}<i>${esc(x.symbol)}</i><b>${fmtPrice(x.price)}</b> `+
           `<span class="${cls}">${ch>0?'+':''}${ch.toFixed(2)}%</span></span>`;});
  setHtml('#tape-crypto',(citems.join('')+citems.join(''))||
          '<span class="dim">загрузка крипты…</span>');
  /* новые события → звук/тост */
  const top=feedEvents[0];
  if(top&&top.id>lastEvent){ if(lastEvent){ toast(top.msg,top.level==='ok'?'ok':top.level==='warn'?'warn':'info'); chime(top.level);} lastEvent=top.id; }
}
function drawCurve(pts,boxId='#curve-box',scale='ofz'){
  const box=$(boxId); if(!box)return;
  if(!pts||!pts.length){box.innerHTML='<div class="empty"><b>Нет данных</b></div>';return;}
  const W=1000,H=330,pl=54,pr=18,padT=18,pb=40;
  const corp=scale==='corp';
  const xs=pts.map(p=>p.x),ys=pts.map(p=>p.y);
  const xmax=corp?Math.max(2,Math.ceil(Math.max(...xs))+1):Math.max(16,Math.ceil(Math.max(...xs))),xmin=0;
  const ymin=Math.floor(Math.min(...ys)*2)/2-.5,ymax=Math.ceil(Math.max(...ys)*2)/2+.5;
  const X=v=>pl+(v-xmin)/(xmax-xmin)*(W-pl-pr), Y=v=>H-pb-(v-ymin)/(ymax-ymin)*(H-padT-pb);
  const col=corp
    ?d=>d>=30?'#f5b544':d>=20?'#ff8a3d':d>=10?'#ff3d81':d>=5?'#22d3ee':d>=2?'#a3e635':'#8b5cf6'
    :d=>d>=45?'#f5b544':d>=30?'#ff8a3d':d>=20?'#ff3d81':d>=10?'#22d3ee':d>=5?'#a3e635':'#8b5cf6';
  const bigD=corp?30:45;
  const steps=[.25,.5,1,2,5,10,20,50,100,200,500,1000];
  const yStep=steps.find(s=>(ymax-ymin)/s<=8)||1000;
  const yFmt=v=>yStep>=1?Math.round(v)+'%':v.toFixed(1)+'%';
  const yr=v=>v===1?'год':(v%10>=2&&v%10<=4&&(v%100<12||v%100>14))?'года':'лет';
  let g='';
  for(let v=Math.ceil(ymin/yStep)*yStep;v<=ymax+1e-9;v=+(v+yStep).toFixed(2)){
    g+=`<line x1="${pl}" y1="${Y(v).toFixed(1)}" x2="${W-pr}" y2="${Y(v).toFixed(1)}" stroke="currentColor" opacity=".09"/>
    <text x="${pl-9}" y="${(Y(v)+4).toFixed(1)}" text-anchor="end" font-size="11.5" fill="currentColor" opacity=".72" font-family="monospace">${yFmt(v)}</text>`;}
  for(let v=0;v<=xmax;v+=corp?1:2){g+=`<line x1="${X(v).toFixed(1)}" y1="${padT}" x2="${X(v).toFixed(1)}" y2="${H-pb}" stroke="currentColor" opacity=".06"/>
    <text x="${X(v).toFixed(1)}" y="${H-pb+20}" text-anchor="middle" font-size="11" fill="currentColor" opacity=".66" font-family="monospace">${v} ${yr(v)}</text>`;}
  const sorted=[...pts].sort((a,b)=>a.x-b.x);
  const line=sorted.map((p,i)=>(i?'L':'M')+X(p.x).toFixed(1)+' '+Y(p.y).toFixed(1)).join(' ');
  const dots=pts.map(p=>`<circle class="pt" cx="${X(p.x).toFixed(1)}" cy="${Y(p.y).toFixed(1)}" r="${p.d>=bigD?7:5}" fill="${col(p.d)}" opacity=".92"
      data-n="${esc(p.name)}" data-y="${p.y}" data-x="${p.x}" data-d="${p.d}" data-s="${p.secid}" style="cursor:pointer"/>`).join('');
  const labels=sorted.filter(p=>p.d>=(corp?20:40)||p.y>=(corp?18:16.9)).slice(0,7).map(p=>
    `<text x="${(X(p.x)+10).toFixed(1)}" y="${(Y(p.y)-8).toFixed(1)}" font-size="10.5" fill="${col(p.d)}" font-family="monospace">${esc(p.name.replace('ОФЗ ',''))}</text>`).join('');
  box.innerHTML=`<svg viewBox="0 0 ${W} ${H}" style="color:var(--text)">
    <defs><linearGradient id="cg" x1="0" y1="0" x2="1" y2="0"><stop offset="0" stop-color="#f5b544"/><stop offset=".55" stop-color="#ff3d81"/><stop offset="1" stop-color="#22d3ee"/></linearGradient></defs>
    ${g}<path d="${line}" fill="none" stroke="url(#cg)" stroke-width="2" opacity=".55"/>${dots}${labels}
    <line x1="${pl}" y1="${H-pb}" x2="${W-pr}" y2="${H-pb}" stroke="currentColor" opacity=".25"/></svg>`;
  box.querySelectorAll('.pt').forEach(c=>{
    c.addEventListener('mousemove',e=>{const t=$('#tip');if(!t)return;t.classList.add('on');
      t.innerHTML=`${c.dataset.n} · ${c.dataset.y}% · ${(+c.dataset.x).toFixed(1)} лет · дисконт ${c.dataset.d}%`;
      t.style.left=Math.min(window.innerWidth-260,e.clientX+14)+'px';t.style.top=(e.clientY-38)+'px';});
    c.addEventListener('mouseleave',()=>toggle('#tip','on',false));
    c.addEventListener('click',()=>openDrawer(c.dataset.s));
  });
}
/* Крипта: свои панели, без выпусков ОФЗ. Наблюдаемые пары — это пары,
   для которых созданы spread-оповещения; спред берём из отдельного среза
   по всем символам, чтобы не зависеть от одной лучшей пары снимка. */
function cryptoWatch(st,cryptoSp){
  const syms=new Set(st.symbols||[]), out=[];
  const live=new Map((((cryptoSp||{}).spreads)||[]).map(s=>[s.symbol,s]));
  for(const a of (st.alerts||[])){
    if(a.kind!=='spread'||!syms.has(a.target))continue;
    const s=live.get(a.target)
      ||(st.best_spread&&st.best_spread.symbol===a.target?st.best_spread:null);
    out.push({symbol:a.target,threshold:Number(a.value)||0,op:a.op||'gte',note:a.note||'',
              net:s?s.net:null,buy:s?s.buy:'',sell:s?s.sell:''});
  }
  return out.slice(0,12);
}
function cryptoEvent(e){
  const syms=(LAST.ofz&&LAST.ofz.symbols)||[];
  const msg=e.msg||'';
  if(!msg||e.kind==='leader'||e.kind==='coupon')return false;
  if(/RU000|SU\d|ОФЗ/i.test(msg))return false;
  return syms.some(s=>msg.includes(s))||/спред/i.test(msg);
}
function renderCryptoWatch(list){
  const el=$('#wl'); if(!el)return;
  if(!list.length){
    el.innerHTML='<div class="empty"><b>Пары не выбраны</b><span>Создайте оповещение по спреду — пара появится здесь.</span></div>';
    return;
  }
  el.innerHTML=list.map(w=>{
    const hit=w.net!=null&&(w.op==='lte'?w.net<=w.threshold:w.net>=w.threshold);
    const net=w.net==null?'—':(w.net>0?'+':'')+w.net.toFixed(3)+'%';
    return `<div class="wl-item" data-sym="${esc(w.symbol)}">
      <span class="grip">◎</span>
      <div><div class="wl-n">${esc(w.symbol)}</div>
        <div class="wl-m">порог ${w.op==='lte'?'≤':'≥'} ${w.threshold}%${w.note?' · '+esc(w.note):''}</div></div>
      <div style="text-align:right"><div class="wl-v ${hit?'up':''}">${net}</div>
        <div class="wl-m">${w.buy?esc(w.buy)+'→'+esc(w.sell):'нет котировок'}</div></div></div>`;
  }).join('');
}
function renderWatch(list){
  const el=$('#wl'); if(!el)return;
  if(!list.length){el.innerHTML='<div class="empty"><b>Пусто</b><span>Отметьте выпуски звёздочкой в таблице.</span></div>';return;}
  el.innerHTML=list.map(b=>`<div class="wl-item" draggable="true" data-secid="${b.secid}">
    <span class="grip">⠿</span>
    <div><div class="wl-n">${esc(b.name)}</div><div class="wl-m">${b.maturity} · ${b.years.toFixed(1)} лет · купон через ${b.days_to_coupon} дн</div></div>
    <div style="text-align:right"><div class="wl-v">${b.ytm.toFixed(2)}%</div><div class="wl-m">${b.price.toFixed(2)}%</div></div></div>`).join('');
  let drag=null;
  el.querySelectorAll('.wl-item').forEach(it=>{
    it.addEventListener('dragstart',()=>{drag=it;it.classList.add('drag');});
    it.addEventListener('dragend',()=>{it.classList.remove('drag');el.querySelectorAll('.over').forEach(x=>x.classList.remove('over'));
      const order=[...el.querySelectorAll('.wl-item')].map(x=>x.dataset.secid);
      fetch('/api/watch/reorder',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({order})});});
    it.addEventListener('dragover',e=>{e.preventDefault();if(drag&&drag!==it){it.classList.add('over');
      const r=it.getBoundingClientRect();el.insertBefore(drag,e.clientY<r.top+r.height/2?it:it.nextSibling);}});
    it.addEventListener('dragleave',()=>it.classList.remove('over'));
    it.addEventListener('click',e=>{if(!e.target.closest('.grip'))openDrawer(it.dataset.secid);});
  });
}
function renderAlerts(list,names){
  const el=$('#al'); if(!el)return;
  if(!list.length){el.innerHTML='<div class="empty"><b>Нет оповещений</b><span>Создайте условие ниже.</span></div>';return;}
  el.innerHTML=list.map(a=>`<div class="al-item"><span class="k ${a.kind}">${a.kind}</span>
    <span class="txt">${esc(a.target_name||(names&&names.get(a.target))||a.target.replace('SU','').replace('RMFS4','').replace('RMFS',''))} ${a.op==='gte'?'≥':'≤'} ${a.value}${a.note?' · '+esc(a.note):''}</span>
    <button class="al-del" data-id="${a.id}" title="Удалить">✕</button></div>`).join('');
  el.querySelectorAll('.al-del').forEach(b=>b.onclick=async()=>{
    const r=await (await fetch('/api/alerts/'+b.dataset.id,{method:'DELETE'})).json();
    toast('Оповещение удалено','warn',async()=>{await fetch('/api/alerts/restore',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(r)});tick(true);});
    tick(true);});
}
function renderEvents(list){
  const el=$('#ev'); if(!el)return;
  el.innerHTML=list.length?list.map(e=>`<div class="ev-item ${e.level}">
    <span class="ev-t">${e.ts.slice(11,16)}</span><span class="ev-m">${esc(e.msg)}</span></div>`).join('')
    :'<div class="empty"><b>Событий пока нет</b></div>';
}
function fillTargets(st,curve){
  const sel=$('#f-target'), kind=$('#f-kind'); if(!sel||!kind)return;
  const cur=sel.value, k=kind.value;
  const names=new Map((curve||st.curve||[]).map(c=>[c.secid,c.name]));
  const opts=k==='spread'?(st.symbols||[]):(curve||st.curve||[]).map(c=>c.secid);
  sel.innerHTML=opts.map(o=>`<option value="${o}">${k==='spread'?o:(names.get(o)||o.replace('SU','ОФЗ ').replace(/RMFS\d/,''))}</option>`).join('');
  if(opts.includes(cur))sel.value=cur;
}
/* ================= таблица: выбор, звёзды, сортировка ================= */
function bindTable(){
  if(!has('#ofz-table')&&!has('#corp-table')&&!has('#ladder-box'))return;
  const T=has('#corp-table')?'#corp-table':'#ofz-table';
  decorateCurveTable();
  $$(`${T} .curve-btn`).forEach(b=>b.onclick=e=>{e.stopPropagation();
    const id=b.dataset.curve,ids=activeCurveIds(),wasOn=ids.includes(id),set=new Set(ids);
    if(wasOn)set.delete(id);else set.add(id);
    setCurveIds([...set],true);applyCurveView();
    toast(wasOn?'Убрано из кривой':'Добавлено в кривую',wasOn?'warn':'ok');});
  $$(`${T} th[data-sort]`).forEach(th=>th.onclick=()=>{
    const k=th.dataset.sort; if(S.sort===k)S.dir=S.dir==='desc'?'asc':'desc'; else{S.sort=k;S.dir='desc';}
    setVal('#s-sort',k); save(); syncLabels(); tick(true);});
  $$(`${T} .star`).forEach(b=>b.onclick=async e=>{e.stopPropagation();
    const id=b.dataset.watch,on=!b.classList.contains('on');
    b.classList.toggle('on',on);
    await fetch('/api/watch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({secid:id})});
    toast(on?'Добавлено в наблюдение':'Снято с наблюдения',on?'ok':'warn',
      on?async()=>{await fetch('/api/watch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({secid:id})});tick(true);}:null);
    const corp=document.body.dataset.page==='corp';
    const st=await (await fetch((corp?'/api/corp/state':'/api/state')+'?'+qs())).json();
    renderWatch(st.watchlist);});
  $$(`${T} tr.row`).forEach(tr=>{
    tr.onclick=e=>{if(e.target.closest('.star')||e.target.closest('.chk'))return;openDrawer(tr.dataset.secid);};
    tr.onkeydown=e=>{if(e.key==='Enter')openDrawer(tr.dataset.secid);};});
  $$(`${T} .chk`).forEach(c=>c.onchange=()=>{c.checked?sel.add(c.dataset.secid):sel.delete(c.dataset.secid);syncBulk();});
  const all=$('#chk-all'); if(all)all.onchange=()=>{$$(`${T} .chk`).forEach(c=>{c.checked=all.checked;
    all.checked?sel.add(c.dataset.secid):sel.delete(c.dataset.secid);});syncBulk();};
  syncBulk();
  $$('#ladder-box .rung').forEach(r=>{r.onclick=()=>openDrawer(r.dataset.secid);
    r.onkeydown=e=>{if(e.key==='Enter')openDrawer(r.dataset.secid);};});
  setTxt('#lad-cnt',$$('#ladder-box .rung').length+' ступеней');
}
function syncBulk(){const b=$('#bulk');if(!b)return;b.classList.toggle('on',sel.size>0);setTxt('#bulk-n',sel.size+' выбрано');}
on('#bulk-on','click',async()=>{await fetch('/api/watch/bulk',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({secids:[...sel],on:true})});toast('Добавлено: '+sel.size,'ok');sel.clear();tick(true);});
on('#bulk-off','click',async()=>{const ids=[...sel];await fetch('/api/watch/bulk',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({secids:ids,on:false})});
  toast('Снято: '+ids.length,'warn',async()=>{await fetch('/api/watch/bulk',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({secids:ids,on:true})});tick(true);});sel.clear();tick(true);});
on('#bulk-clear','click',()=>{sel.clear();$$('.tbl .chk').forEach(c=>c.checked=false);syncBulk();});
/* ================= карточка выпуска ================= */
let drSec=null;
async function openDrawer(secid){
  drSec=secid; toggle('#scrim','on',true); toggle('#drawer','on',true); setAttr('#drawer','aria-hidden','false');
  setHtml('#dr-b','<div class="skel"></div><div class="skel" style="width:70%"></div>');
  const base=document.body.dataset.page==='corp'?'/api/corp/bond/':'/api/bond/';
  const d=await (await fetch(base+secid+'?'+qs())).json();
  if(d.error){setHtml('#dr-b','<div class="empty"><b>Выпуск не найден</b></div>');return;}
  const b=d.bond, R=d.regular, I=d.iis;
  setTxt('#dr-t',b.name); setTxt('#dr-s',b.secid+' · '+b.isin);
  const hist=d.hist.map(h=>h.ytm);
  const cells=[['Цена',b.price.toFixed(2)+'%'],['YTM',b.ytm.toFixed(2)+'%'],['Дисконт',b.discount.toFixed(1)+'%'],
    ['Купон',b.coupon.toFixed(2)+' ₽'],['НКД',b.accrued.toFixed(2)+' ₽'],['Полная цена',nf(b.full_price)+' ₽'],
    ['Погашение',b.maturity],['Срок',b.years.toFixed(1)+' лет'],['До купона',b.days_to_coupon+' дн'],['Оборот',(b.turnover/1e6).toFixed(0)+' млн']];
  if(b.issuer) cells.push(['Эмитент',esc(b.issuer)],['Тип',esc(b.bond_type||'—')],['Листинг','уровень '+(b.list_level||'—')]);
  setHtml('#dr-b',`
    <div class="dr-grid">${cells.map(c=>`<div class="dr-cell"><div class="l">${c[0]}</div><div class="v ${String(c[1]).length>9?'small':''}">${c[1]}</div></div>`).join('')}</div>
    <div class="dr-sec"><h4>История доходности</h4><svg id="dr-spark" viewBox="0 0 400 90" style="width:100%;height:90px"></svg></div>
    <div class="dr-sec"><h4>Расчёт при бюджете ${nf(S.budget)} ₽</h4>
      <div class="dr-grid">
        <div class="dr-cell"><div class="l">Обычный счёт</div><div class="v">${nf(R.final)} ₽</div><div class="wl-m">${R.bonds_in}→${R.bonds_out} шт · CAGR ${R.cagr}%</div></div>
        <div class="dr-cell" style="border-color:var(--gold)"><div class="l">ИИС-3 + вычет</div><div class="v" style="color:var(--gold-2)">${nf(I.total)} ₽</div><div class="wl-m">${I.bonds_in}→${I.bonds_out} шт · CAGR ${I.cagr}%</div></div>
      </div></div>
    <div class="dr-sec"><h4>Ближайшие купоны</h4><div class="cp-list">
      ${d.coupons.map((c,i)=>`<div class="cp ${i===0?'next':''}"><span>${c.date}</span><span>${c.amount.toFixed(2)} ₽ × ${R.bonds_in} шт = ${nf(c.amount*R.bonds_in)} ₽</span></div>`).join('')||'<span class="dim">нет данных</span>'}
    </div></div>`);
  const el=$('#dr-spark');
  if(hist.length>1){const mn=Math.min(...hist),mx=Math.max(...hist),rg=(mx-mn)||1;
    const pts=hist.map((v,i)=>[i/(hist.length-1)*400,84-((v-mn)/rg)*72-6]);
    const dd=pts.map((p,i)=>(i?'L':'M')+p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' ');
    el.innerHTML=`<defs><linearGradient id="dg" x1="0" x2="1"><stop offset="0" stop-color="#22d3ee"/><stop offset="1" stop-color="#f5b544"/></linearGradient></defs>
      <path d="${dd} L400 90 L0 90 Z" fill="url(#dg)" opacity=".13"/><path d="${dd}" fill="none" stroke="url(#dg)" stroke-width="2"/>`;
  } else el.innerHTML='<text x="10" y="45" font-size="12" fill="currentColor" opacity=".5">история накапливается…</text>';
  setTxt('#dr-watch',d.watched?'★ Снять с наблюдения':'★ В наблюдение');
}
function closeDrawer(){toggle('#scrim','on',false);toggle('#drawer','on',false);setAttr('#drawer','aria-hidden','true');}
on('#scrim','click',closeDrawer); on('#dr-x','click',closeDrawer);
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDrawer();});
on('#dr-watch','click',async()=>{if(!drSec)return;await fetch('/api/watch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({secid:drSec})});openDrawer(drSec);tick(true);});
on('#dr-alert','click',async()=>{if(!drSec)return;const base=document.body.dataset.page==='corp'?'/api/corp/bond/':'/api/bond/';
  const b=await (await fetch(base+drSec+'?'+qs())).json();
  await fetch('/api/alerts',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind:'ytm',target:drSec,op:'gte',value:+(b.bond.ytm+.4).toFixed(2),note:'из карточки'})});
  toast('Оповещение создано','ok');tick(true);});
on('#dr-calc','click',()=>{closeDrawer();const c=$('#calc');if(c)c.scrollIntoView({behavior:'smooth'});else location.href=document.body.dataset.page==='corp'?'/corp':'/ofz';tick(true);});
/* ================= пульт ================= */
function syncLabels(){
  const yw=v=>v===1?'год':(v%10>=2&&v%10<=4&&(v%100<12||v%100>14))?'года':'лет';
  setTxt('#l-hor',S.horizon+' '+yw(S.horizon)); setTxt('#l-bud',nf(S.budget)+' ₽');
  setTxt('#l-turn',S.minturn+' млн'); setTxt('#l-spr',S.spread.toFixed(2)+'%');
  setTxt('#l-com',S.commission.toFixed(2)+'%');
  $$('#seg-hor button').forEach(b=>b.classList.toggle('on',+b.dataset.v===S.horizon));
  $$('#seg-metric button').forEach(b=>b.classList.toggle('on',b.dataset.v===S.metric));
  $$('#seg-acc button').forEach(b=>b.classList.toggle('on',b.dataset.v===S.account));
  setVal('#r-bud',S.budget); setVal('#r-turn',S.minturn); setVal('#r-spr',S.spread);
  setVal('#n-com',S.commission); setVal('#s-mode',S.mode); setVal('#s-rungs',S.rungs);
  setVal('#s-int',S.interval); setVal('#i-q',S.q); setVal('#s-sort',S.sort);
  toggle('#t-watch','pri',S.watch);
  setTxt('#t-dir',S.dir==='desc'?'▼ По убыванию':'▲ По возрастанию');
  setAttr('#b-csv','href',(document.body.dataset.page==='corp'?'/export_corp.csv':'/export.csv')+'?'+qs());
}
function bindSeg(id,key,num){$$('#'+id+' button').forEach(b=>b.onclick=()=>{S[key]=num?+b.dataset.v:b.dataset.v;save();syncLabels();tick(true);});}
bindSeg('seg-hor','horizon',true); bindSeg('seg-metric','metric',false); bindSeg('seg-acc','account',false);
on('#r-bud','input',e=>{S.budget=+e.target.value;save();syncLabels();}); on('#r-bud','change',()=>tick(true));
on('#r-turn','input',e=>{S.minturn=+e.target.value;save();syncLabels();}); on('#r-turn','change',()=>tick(true));
on('#r-spr','input',e=>{S.spread=+e.target.value;save();syncLabels();}); on('#r-spr','change',()=>tick(true));
on('#n-com','change',e=>{S.commission=Math.max(0,+e.target.value||0);save();syncLabels();tick(true);});
$$('.stepper button').forEach(b=>b.onclick=()=>{S.commission=Math.max(0,+(S.commission+ +b.dataset.step).toFixed(2));save();syncLabels();tick(true);});
on('#s-mode','change',e=>{S.mode=e.target.value;save();tick(true);});
on('#s-rungs','change',e=>{S.rungs=+e.target.value;save();tick(true);});
on('#s-int','change',e=>{S.interval=+e.target.value;save();restart();});
on('#s-sort','change',e=>{S.sort=e.target.value;save();syncLabels();tick(true);});
let qt=null; on('#i-q','input',e=>{clearTimeout(qt);qt=setTimeout(()=>{S.q=e.target.value;save();tick(true);},280);});
on('#t-watch','click',()=>{S.watch=!S.watch;save();syncLabels();tick(true);});
on('#t-dir','click',()=>{S.dir=S.dir==='desc'?'asc':'desc';save();syncLabels();tick(true);});
on('#b-reset','click',()=>{S=pageDef();save();syncLabels();tick(true);toast('Настройки сброшены','info');});
on('#b-rand','click',()=>{const hs=IS_CORP?[1,2,3,5]:[7,10,15,20];S.horizon=hs[Math.floor(Math.random()*hs.length)];
  S.metric=['ytm','discount','score'][Math.floor(Math.random()*3)];
  S.budget=(Math.floor(Math.random()*10)+1)*100000; S.minturn=[0,5,20,50][Math.floor(Math.random()*4)];
  S.mode=['ytm','flat','par','none'][Math.floor(Math.random()*4)]; S.spread=+(Math.random()*1.5).toFixed(2);
  save();syncLabels();tick(true);toast('Случайный сценарий применён','info');});
on('#b-json','click',async()=>{const corp=document.body.dataset.page==='corp';
  const d=await (await fetch((corp?'/api/corp':'/api/ofz')+'?'+qs())).json();
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(d,null,2)],{type:'application/json'}));
  a.download=corp?'corp.json':'ofz.json';a.click();toast('JSON выгружен','ok');});
on('#curve-reset','click',resetCurve);
on('#corp-curve-reset','click',resetCurve);
on('#refresh','click',()=>tick(true));
on('#reconnect','click',async()=>{toast('Переподключение…','info');const r=await (await fetch('/api/reconnect',{method:'POST'})).json();
  toast(r.mode==='live'?'Живые данные получены':'Сеть недоступна — демо-режим',r.mode==='live'?'ok':'warn');tick(true);});
on('#pause','click',()=>{paused=!paused;setTxt('#pause',paused?'▶':'⏸');toggle('#pause','off',paused);
  toast(paused?'Опрос приостановлен':'Опрос возобновлён','info');tick(true);});
on('#sound','click',()=>{sound=!sound;localStorage.setItem('kz.sound',sound?'1':'0');
  setTxt('#sound',sound?'🔔':'🔕');toggle('#sound','off',!sound);if(sound)chime('info');});
on('#theme','click',()=>{const t=document.documentElement.dataset.theme==='dark'?'light':'dark';
  document.documentElement.dataset.theme=t;localStorage.setItem('kz.theme',t);tick(true);});
on('#f-kind','change',async()=>{const corp=document.body.dataset.page==='corp';
  const st=await (await fetch((corp?'/api/corp/state':'/api/state')+'?'+qs())).json();fillTargets(st,corp?st.curve:null);
  setVal('#f-val',$('#f-kind').value==='spread'?S.spread:17);});
on('#f-add','click',async()=>{await fetch('/api/alerts',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({kind:$('#f-kind').value,target:$('#f-target').value,op:$('#f-op').value,value:+$('#f-val').value,note:$('#f-note').value})});
  setVal('#f-note','');toast('Оповещение создано','ok');tick(true);});
/* сохранённые виды */
function views(){return JSON.parse(localStorage.getItem('kz.views')||'[]');}
function renderViews(){
  const box=$('#views'); if(!box)return;
  box.querySelectorAll('.chip').forEach(c=>c.remove());
  views().forEach((v,i)=>{const c=document.createElement('span');c.className='chip';
    c.innerHTML=`${esc(v.name)} <span class="x">✕</span>`;
    c.onclick=e=>{if(e.target.classList.contains('x')){const a=views();a.splice(i,1);localStorage.setItem('kz.views',JSON.stringify(a));renderViews();return;}
      S=Object.assign({},pageDef(),v.s);save();syncLabels();tick(true);toast('Вид «'+v.name+'» применён','info');};
    box.appendChild(c);});
}
on('#b-save','click',()=>{const name=prompt('Название вида:','Горизонт '+S.horizon+' · '+S.metric);if(!name)return;
  const a=views();a.push({name,s:Object.assign({},S)});localStorage.setItem('kz.views',JSON.stringify(a));renderViews();toast('Вид сохранён','ok');});
/* ================= пересчёт исследования v3 ================= */
const RESEARCH_PARAMS_KEY='kz.research.params';
function runParams(){
  const num=s=>Number($(s)&&$(s).value);
  return {goal:num('#run-goal'),amount:num('#run-amount'),horizon:Math.round(num('#run-horizon'))};
}
function savedResearchParams(){
  try{
    const p=JSON.parse(localStorage.getItem(RESEARCH_PARAMS_KEY)||'null');
    return p&&typeof p==='object'?p:null;
  }catch(e){return null;}
}
function applyResearchParams(p){
  if(!p)return;
  if(p.goal!=null&&isFinite(+p.goal))setVal('#run-goal',p.goal);
  if(p.amount!=null&&isFinite(+p.amount))setVal('#run-amount',p.amount);
  if(p.horizon!=null&&isFinite(+p.horizon))setVal('#run-horizon',Math.round(+p.horizon));
}
function saveResearchParams(p){
  const clean={};
  for(const k of ['goal','amount','horizon']){
    if(p[k]!=null&&isFinite(+p[k]))clean[k]=+p[k];
  }
  if(Object.keys(clean).length)localStorage.setItem(RESEARCH_PARAMS_KEY,JSON.stringify(clean));
}
async function startResearch(mode){
  const status=$('#run-status'), result=$('#run-result');
  if(!status)return;
  const btns=[$('#run-today'),$('#run-full')].filter(Boolean);
  btns.forEach(b=>b.disabled=true);
  status.className='run-status running';
  status.textContent='Задача запускается…';
  result.innerHTML='';
  const params=runParams();
  saveResearchParams(params);
  try{
    const r=await fetch('/api/research/run',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(Object.assign({mode},params))});
    const d=await r.json();
    if(!r.ok)throw new Error(d.error||'HTTP '+r.status);
    await pollResearch(d.job,status,result);
  }catch(e){
    status.className='run-status err';status.textContent='Ошибка: '+e.message;
  }finally{btns.forEach(b=>b.disabled=false);}
}
async function pollResearch(id,status,result){
  for(let i=0;i<7200;i++){
    await new Promise(res=>setTimeout(res,1000));
    const r=await fetch('/api/research/job/'+encodeURIComponent(id));
    if(!r.ok)throw new Error('задача не найдена');
    const j=await r.json();
    if(j.status==='running'){
      const tail=(j.log||'').trim().split('\n').pop()||'';
      status.textContent='Выполняется · '+(j.mode==='full'?'полный пересчёт':'dd_today')+(tail?' · '+tail.slice(-110):'');
      continue;
    }
    if(j.status==='done'){
      status.className='run-status ok';
      const v=j.result||{};
      status.textContent='Готово · срез '+(v.date||'—');
      result.innerHTML='<span>Цель <b>'+(v.goal??'—')+'x</b></span>'+
        '<span>Сумма <b>'+nf(v.amount||0)+' ₽</b></span>'+
        '<span>Горизонт <b>'+(v.horizon??'—')+' дн.</b></span>'+
        '<span>Кандидатов <b>'+(v.candidates??0)+'</b></span>'+
        '<span>Средний <b>'+(v.mean??'—')+'x</b></span>'+
        '<span>Прогноз альтов <b>'+(v.forecast_rows??0)+'</b></span>';
      toast('Аналитика пересчитана','ok');
      setTimeout(()=>location.reload(),1400);
    }else{
      status.className='run-status err';status.textContent='Ошибка: '+(j.error||'пересчёт прерван');
      if(j.log)result.innerHTML='<pre class="run-log">'+esc(j.log)+'</pre>';
    }
    return;
  }
  throw new Error('таймаут ожидания пересчёта');
}
function bindResearchRun(){
  const form=$('#research-run-form');if(!form)return;
  const saved=savedResearchParams();
  applyResearchParams(saved);
  form.addEventListener('submit',e=>{e.preventDefault();startResearch('today');});
  $$('#research-run-form input').forEach(i=>i.addEventListener('change',()=>saveResearchParams(runParams())));
  on('#run-full','click',()=>startResearch('full'));
  fetch('/api/research/v3').then(r=>r.json()).then(v=>{
    const t=(v&&v.today)||{};
    setTxt('#run-current','сейчас: '+(t.goal??'—')+'x · '+nf(t.amount||0)+' ₽ · '+(t.horizon??'—')+' дн. · срез '+(t.date||'—'));
    // Если пользователь ещё ничего не вводил, показываем параметры опубликованного среза.
    if(!saved)applyResearchParams({goal:t.goal,amount:t.amount,horizon:t.horizon});
  }).catch(()=>{});
}
/* ================= сценарный прогноз альтов ================= */
function bindForecast(){
  const tabs=$('#forecast-tabs');if(!tabs)return;
  const buttons=$$('#forecast-tabs button');
  const views=$$('[data-forecast-view]');
  buttons.forEach(b=>{b.onclick=()=>{
    const h=b.dataset.forecastH;
    buttons.forEach(x=>x.classList.toggle('on',x===b));
    views.forEach(v=>{v.hidden=v.dataset.forecastView!==String(h);});
  };});
}
/* ================= альты: аналитика за 3 года ================= */
const ALT={rows:[],total:0,limit:120,offset:0,view:'e',base:'',series:null,cache:{},geom:null};
const ALT_KEY='kz.alt3y';
function altPrefs(){try{return JSON.parse(localStorage.getItem(ALT_KEY)||'{}')||{};}catch(e){return{};}}
function saveAltPrefs(p){localStorage.setItem(ALT_KEY,JSON.stringify(p));}
function altNum(v,d=1){return v==null||v===''?'—':Number(v).toFixed(d);}
function altPct(v,d=1){return v==null||v===''?'—':(Number(v)>0?'+':'')+Number(v).toFixed(d)+'%';}
function altCls(v){return Number(v)>0?'up':(Number(v)<0?'down':'flat');}
function altParams(extra){
  const q=new URLSearchParams();
  q.set('q',($('#as-q')||{}).value?$('#as-q').value.trim():'');
  q.set('min_qvol',($('#as-minq')||{}).value||'0');
  q.set('positive_only',!!($('#as-positive')&&$('#as-positive').checked));
  q.set('liquid_only',!!($('#as-liquid')&&$('#as-liquid').checked));
  q.set('sort',($('#as-sort')||{}).value||'qvol_avg_m');
  const ob=$('#as-order'); q.set('order',ob?ob.dataset.order:'desc');
  Object.entries(extra||{}).forEach(([k,v])=>q.set(k,String(v)));
  return q.toString();
}
function altRow(r,i){
  const cell=(v,d=1)=>`<td class="num ${altCls(v)}">${altPct(v,d)}</td>`;
  const plain=v=>`<td class="num">${altNum(v,1)}</td>`;
  return `<tr data-as-base="${esc(r.base)}" data-as-index="${i}" class="${r.base===ALT.base?'as-sel':''}">
    <td><b>${esc(r.base)}</b>${r.enriched?' <span class="badge ok" title="Есть рыночные данные">◆</span>':''}</td>
    ${cell(r.total_pct)} ${cell(r.cagr_pct)} ${cell(r.max_dd_pct)} ${cell(r.dd95_pct)}
    ${plain(r.vol_ann_pct)} ${plain(r.vol30_pct)} ${plain(r.sharpe,2)} ${plain(r.calmar,2)}
    ${cell(r.ret30_pct)} ${cell(r.ret90_pct)} ${cell(r.ret365_pct)}
    ${plain(r.qvol_avg_m,2)} ${plain(r.qvol_last_m,2)} ${cell(r.qvol_trend_pct,0)}
    ${plain(r.corr_btc,2)} ${plain(r.beta_btc,2)}
    ${cell(r.ret_risk_on_pct,0)} ${cell(r.ret_risk_off_pct,0)} ${cell(r.from_hi_pct)}
    ${plain(r.underwater_pct,0)}
    <td class="num"><span class="${altCls(r.best_day_pct)}">${altPct(r.best_day_pct,0)}</span> /
      <span class="${altCls(r.worst_day_pct)}">${altPct(r.worst_day_pct,0)}</span></td>
    ${plain(r.pos_days_pct,0)}
    <td><button type="button" class="btn xs gh" data-as-detail title="Рыночные данные и заметки">⋯</button></td>
  </tr>`;
}
function altDetail(r){
  const items=[
    ['Биржа',r.exchange],['Дней в окне',r.days],['Цена',r.close],
    ['Макс / мин 3 г.',altNum(r.hi3y,6)+' / '+altNum(r.lo3y,6)],
    ['К SMA50',altPct(r.sma50_dev_pct)],
    ['Рынок $M',altNum(r.mcap_m)+' / FDV '+altNum(r.fdv_m)],
    ['FDV / mcap',altNum(r.fdv_mcap,2)],['В обращении',altPct(r.circ_ratio_pct,0)],
    ['От ATH',altPct(r.ath_change_pct,0)],['Спред',altNum(r.spread_bps,2)+' bps'],
    ['Слиппейдж $10k',altNum(r.slip10k_bps,2)+' bps'],
    ['Funding',altPct(r.funding_ann_pct,2)+(r.funding_symbol?' · '+r.funding_symbol:'')],
  ].map(([k,v])=>`<span>${esc(k)} <b>${esc(v==null?'—':v)}</b></span>`).join('');
  const notes=Object.entries(r.manual||{}).map(([k,v])=>
    `<span class="as-note"><b>${esc(k)}:</b> ${esc(v)}</span>`).join('');
  return `<tr class="as-detail"><td colspan="24"><div class="as-detail-grid">${items}${notes}</div></td></tr>`;
}
async function altLoad(reset){
  const body=$('#as-tbody'); if(!body)return;
  if(reset){ALT.offset=0;body.innerHTML='';}
  try{
    const res=await fetch('/api/alt-stats?'+altParams({limit:ALT.limit,offset:ALT.offset}));
    if(!res.ok)throw new Error('HTTP '+res.status);
    const d=await res.json();
    ALT.total=d.total||0;
    const start=reset?0:ALT.rows.length;
    ALT.rows=reset?(d.rows||[]):ALT.rows.concat(d.rows||[]);
    body.insertAdjacentHTML('beforeend',(d.rows||[]).map((r,i)=>altRow(r,start+i)).join('')
      ||'<tr><td colspan="24" style="padding:16px;color:var(--muted)">Ничего не найдено</td></tr>');
    setTxt('#as-count',`Показано ${ALT.rows.length} из ${ALT.total} · срез ${d.as_of||'—'} · ${d.start||''}`);
    const more=$('#as-more'); if(more)more.hidden=ALT.rows.length>=ALT.total;
    const csv=$('#as-csv'); if(csv)csv.href='/api/alt-stats.csv?'+altParams({});
    $$('#as-tbody tr[data-as-base]').forEach(tr=>tr.classList.toggle('as-sel',tr.dataset.asBase===ALT.base));
  }catch(e){
    setTxt('#as-count','Ошибка загрузки: '+e.message);
  }
}
function altDraw(){
  const box=$('#as-chart-svg'); if(!box)return;
  const pts=(ALT.series&&ALT.series.points)||[];
  if(!pts.length){box.innerHTML='<text x="480" y="150" text-anchor="middle" font-size="13" fill="currentColor">Нет недельных рядов</text>';return;}
  const key={e:'e',dd:'dd',v:'v'}[ALT.view]||'e';
  const W=960,H=300,pl=62,pr=16,pt=18,pb=36;
  const vals=pts.map(p=>Number(p[key])||0);
  let lo=Math.min(...vals),hi=Math.max(...vals);
  if(key==='e'){lo=Math.min(lo,100);hi=Math.max(hi,100);}
  if(key==='dd'){hi=Math.max(hi,0);}
  if(key==='v'){lo=Math.min(lo,0);}
  const pad=(hi-lo)*.08||1; lo-=pad; hi+=pad;
  const X=i=>pl+(W-pl-pr)*(pts.length===1?0:i/(pts.length-1));
  const Y=v=>pt+(H-pt-pb)*(1-(v-lo)/(hi-lo));
  let grid='';
  for(let t=0;t<=4;t++){
    const v=lo+(hi-lo)*t/4, y=Y(v);
    grid+=`<line x1="${pl}" y1="${y.toFixed(1)}" x2="${W-pr}" y2="${y.toFixed(1)}" stroke="currentColor" opacity=".09"/>`+
      `<text x="${pl-9}" y="${(y+4).toFixed(1)}" text-anchor="end" font-size="11" fill="currentColor" opacity=".65" font-family="monospace">${v.toFixed(0)}%</text>`;
  }
  for(let t=0;t<=4;t++){
    const i=Math.round((pts.length-1)*t/4), x=X(i);
    grid+=`<line x1="${x.toFixed(1)}" y1="${pt}" x2="${x.toFixed(1)}" y2="${H-pb}" stroke="currentColor" opacity=".05"/>`+
      `<text x="${x.toFixed(1)}" y="${H-pb+21}" text-anchor="middle" font-size="10.5" fill="currentColor" opacity=".6" font-family="monospace">${esc(pts[i].d.slice(0,7))}</text>`;
  }
  const d=pts.map((p,i)=>`${i?'L':'M'}${X(i).toFixed(1)},${Y(Number(p[key])||0).toFixed(1)}`).join(' ');
  const baseY=key==='dd'?Y(0):H-pb;
  const area=`${d} L${X(pts.length-1).toFixed(1)},${baseY.toFixed(1)} L${X(0).toFixed(1)},${baseY.toFixed(1)} Z`;
  const color=key==='e'?'var(--cyan)':(key==='dd'?'var(--magenta)':'var(--gold)');
  box.innerHTML=`<g style="color:var(--text)">${grid}</g>`+
    `<path d="${area}" fill="${color}" opacity=".13"/>`+
    `<path d="${d}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round"/>`+
    `<line id="as-cross" y1="${pt}" y2="${H-pb}" stroke="${color}" opacity="0"/>`+
    `<circle id="as-dot" r="4" fill="${color}" stroke="var(--ink-800)" stroke-width="2" opacity="0"/>`;
  ALT.geom={pts,key,X,Y,W,H,pl,pr};
  const skel=$('#as-chart-skel'); if(skel)skel.hidden=true;
  setTxt('#as-chart-cap',(ALT.series.base||'—')+' · '+(ALT.series.start||'')+' … '+(ALT.series.as_of||'')+
    ' · '+pts.length+' точек');
}
function altHover(ev){
  const g=ALT.geom,box=$('#as-chart-svg'),tip=$('#as-hover');
  if(!g||!box||!tip)return;
  const rect=box.getBoundingClientRect();
  if(!rect.width)return;
  const x=(ev.clientX-rect.left)/rect.width*g.W;
  if(x<g.pl||x>g.W-g.pr){tip.hidden=true;return;}
  const i=Math.max(0,Math.min(g.pts.length-1,Math.round((x-g.pl)/(g.W-g.pl-g.pr)*(g.pts.length-1))));
  const p=g.pts[i],px=g.X(i),py=g.Y(Number(p[g.key])||0);
  const cross=$('#as-cross'),dot=$('#as-dot');
  if(cross){cross.setAttribute('x1',px);cross.setAttribute('x2',px);cross.setAttribute('opacity','.45');}
  if(dot){dot.setAttribute('cx',px);dot.setAttribute('cy',py);dot.setAttribute('opacity','1');}
  const labels={e:'К старту',dd:'Просадка',v:'Vol30'};
  tip.innerHTML=`<b>${esc(p.d)}</b> · ${labels[g.key]||''} <b>${altPct(p[g.key])}</b>`;
  tip.hidden=false;
  const host=$('#as-chart').getBoundingClientRect();
  tip.style.left=Math.min(host.width-190,Math.max(4,ev.clientX-host.left+12))+'px';
  tip.style.top=Math.max(4,ev.clientY-host.top-42)+'px';
}
async function altSelect(base){
  base=String(base||'').trim().toUpperCase(); if(!base)return;
  ALT.base=base; setVal('#as-base',base);
  $$('#as-quick button').forEach(b=>b.classList.toggle('on',b.dataset.asBase===base));
  $$('#as-tbody tr[data-as-base]').forEach(tr=>tr.classList.toggle('as-sel',tr.dataset.asBase===base));
  const p=altPrefs();p.base=base;saveAltPrefs(p);
  setTxt('#as-chart-cap',base+' · загрузка…');
  try{
    if(!ALT.cache[base]){
      const res=await fetch('/api/alt-stats/series/'+encodeURIComponent(base));
      if(!res.ok)throw new Error('нет данных');
      ALT.cache[base]=await res.json();
    }
    ALT.series=ALT.cache[base];
    altDraw();
  }catch(e){
    ALT.series=null;ALT.geom=null;
    const box=$('#as-chart-svg');
    if(box)box.innerHTML='<text x="480" y="150" text-anchor="middle" font-size="13" fill="currentColor">Нет недельных рядов для '+esc(base)+'</text>';
    setTxt('#as-chart-cap',base+' · нет данных');
  }
}
function altSetView(view){
  ALT.view=view;
  $$('#as-chart-tabs button').forEach(b=>b.classList.toggle('on',b.dataset.asView===view));
  const p=altPrefs();p.view=view;saveAltPrefs(p);
  altDraw();
}
function bindAltStats(){
  if(!$('#as-table'))return;
  const prefs=altPrefs();
  if(prefs.view&&['e','dd','v'].includes(prefs.view))ALT.view=prefs.view;
  $$('#as-chart-tabs button').forEach(b=>b.classList.toggle('on',b.dataset.asView===ALT.view));
  let deb=null;
  const reload=()=>{clearTimeout(deb);deb=setTimeout(()=>altLoad(true),220);};
  on('#as-q','input',reload);
  on('#as-minq','change',reload);
  on('#as-positive','change',reload);
  on('#as-liquid','change',reload);
  on('#as-sort','change',()=>altLoad(true));
  on('#as-order','click',()=>{
    const b=$('#as-order'),next=b.dataset.order==='desc'?'asc':'desc';
    b.dataset.order=next;b.textContent=next==='desc'?'↓ убыв.':'↑ возр.';
    altLoad(true);
  });
  on('#as-apply','click',()=>altLoad(true));
  on('#as-more','click',()=>{ALT.offset+=ALT.limit;altLoad(false);});
  $$('#as-table thead th[data-as-sort]').forEach(th=>th.addEventListener('click',()=>{
    setVal('#as-sort',th.dataset.asSort);altLoad(true);
  }));
  const body=$('#as-tbody');
  body.addEventListener('click',e=>{
    const det=e.target.closest('[data-as-detail]');
    if(det){
      e.stopPropagation();
      const tr=det.closest('tr'),next=tr.nextElementSibling;
      if(next&&next.classList.contains('as-detail')){next.remove();return;}
      const r=ALT.rows[Number(tr.dataset.asIndex)];
      if(r)tr.insertAdjacentHTML('afterend',altDetail(r));
      return;
    }
    const tr=e.target.closest('tr[data-as-base]');
    if(tr)altSelect(tr.dataset.asBase);
  });
  on('#as-base','change',e=>altSelect(e.target.value));
  $$('#as-quick button').forEach(b=>b.addEventListener('click',()=>altSelect(b.dataset.asBase)));
  $$('#as-chart-tabs button').forEach(b=>b.addEventListener('click',()=>altSetView(b.dataset.asView)));
  $('#as-chart-svg').addEventListener('mousemove',altHover);
  $('#as-chart-svg').addEventListener('mouseleave',()=>{
    const tip=$('#as-hover');if(tip)tip.hidden=true;
    const c=$('#as-cross'),d=$('#as-dot');if(c)c.setAttribute('opacity','0');if(d)d.setAttribute('opacity','0');
  });
  altLoad(true);
  altSelect($('#as-base').value||prefs.base||'AAVE');
}
/* ================= живой paper-сигнал ================= */
const SIG={data:null,job:null,busy:false};
const SIG_SEEN='kz.signal.seen';
function sigPrice(v){const n=Number(v)||0;return n>=100?n.toFixed(2):n>=1?n.toFixed(4):n.toPrecision(4);}
function sigPct(v,d=2){return v==null?'—':(Number(v)>0?'+':'')+Number(v).toFixed(d)+'%';}
function sigTest(r){return (r.validation&&r.validation.test)||{};}
function sigTime(value){
  const s=String(value||'');
  return s?s.slice(5,16).replace('T',' '):'—';
}
function sigStamp(value){
  const s=String(value||'');
  return s?s.slice(0,16).replace('T',' ')+' UTC':'—';
}
function sigSideLabel(side){return side==='long'?'LONG':'SHORT';}
/* Боковые панели /signal: только опубликованный paper-срез, без ОФЗ и формы алертов. */
function renderSignalSide(error){
  const wl=$('#wl'),al=$('#al'),ev=$('#ev');
  if(!wl&&!al&&!ev)return;
  const d=SIG.data;
  if(!d){
    const title=error?'Сигнальный срез не загружен':'Загрузка сигнала…';
    const sub=error?esc(error):'Читаю опубликованный paper-срез.';
    if(wl)wl.innerHTML=`<div class="empty"><b>${title}</b><span>${sub}</span></div>`;
    if(al)al.innerHTML='<div class="empty"><b>Оповещений пока нет</b><span>Журнал появится после загрузки среза.</span></div>';
    if(ev)ev.innerHTML='<div class="empty"><b>Лента пуста</b><span>Проверка гипотез ещё не загружена.</span></div>';
    return;
  }
  const signals=(d.signals||[]).filter(r=>r&&typeof r==='object');
  const candidates=(d.candidates||[]).filter(r=>r&&typeof r==='object');
  const history=(d.history||[]).filter(r=>r&&typeof r==='object');
  const stats=d.stats||{};
  if(wl){
    wl.innerHTML=signals.length?signals.slice(0,10).map(r=>{
      const t=sigTest(r);
      return `<div class="wl-item side-sig">
        <span class="grip ${r.side==='long'?'up':'down'}">${r.side==='long'?'▲':'▼'}</span>
        <div><div class="wl-n">${esc(r.base)} <span class="${r.side==='long'?'up':'down'}">${esc(r.side)}</span></div>
          <div class="wl-m">${esc(r.tf)} · ${esc(r.kind)} · держим ${esc(r.hold_minutes||'—')} мин</div></div>
        <div style="text-align:right"><div class="wl-v ${altCls(t.exp_pct)}">${sigPct(t.exp_pct,2)}</div>
          <div class="wl-m">тест · ${esc(t.trades||0)} сделок</div></div>
      </div>`;}).join('')
      : '<div class="empty"><b>Активных сигналов нет</b><span>Триггеры не прошли train/test, placebo или паузу после прошлого сигнала.</span></div>';
  }
  if(al){
    const rows=history.slice(0,10).map(r=>{
      const t=sigTest(r);
      return `<div class="al-item side-alert">
        <span class="k ${r.side==='long'?'long':'short'}">${sigSideLabel(r.side)}</span>
        <span class="txt" title="${esc(r.base)} ${esc(r.tf)} ${esc(r.kind)}"><b>${esc(r.base)}</b> ${esc(r.tf)} · ${esc(r.kind)} · ${sigPct(t.exp_pct,2)}</span>
        <span class="ev-t">${esc(sigTime(r.bar_at))}</span></div>`;}).join('');
    const summary=history.length
      ?`<div class="al-item side-alert-sum"><span class="k">paper</span><span class="txt">${esc(stats.signals||0)} активн. · ${esc(stats.candidates||0)} кандидатов · срез ${esc(sigTime(d.as_of))}</span></div>`
      :'';
    al.innerHTML=summary+(rows||'<div class="empty"><b>Оповещений пока нет</b><span>Они появятся после первого подтверждённого сигнала.</span></div>');
  }
  if(ev){
    const events=[];
    signals.forEach(r=>events.push({...r,_event:'signal'}));
    candidates.forEach(r=>events.push({...r,_event:'candidate'}));
    events.sort((a,b)=>String(b.bar_at||'').localeCompare(String(a.bar_at||'')));
    const rows=events.slice(0,16).map(r=>r._event==='signal'
      ?`<div class="ev-item ok"><span class="ev-t">${esc(sigTime(r.bar_at))}</span>
        <span class="ev-m"><b>${esc(r.base)}</b> ${esc(r.tf)} · сигнал ${esc(r.side)} ${esc(r.kind)} · тест ${sigPct(sigTest(r).exp_pct,2)}</span></div>`
      :`<div class="ev-item info"><span class="ev-t">${esc(sigTime(r.bar_at))}</span>
        <span class="ev-m"><b>${esc(r.base)}</b> ${esc(r.tf)} · кандидат ${esc(r.side)} ${esc(r.kind)} — ${esc(r.reject||'не прошёл проверку')}</span></div>`).join('');
    const head=`<div class="ev-item info"><span class="ev-t">${esc(sigTime(d.built_at))}</span>
      <span class="ev-m">срез проверен: ${esc(stats.checked||0)} гипотез · ${esc(stats.signals||0)} сигналов · ${esc(stats.candidates||0)} кандидатов</span></div>`;
    ev.innerHTML=head+(rows||'<div class="empty"><b>Кандидатов нет</b><span>В этом срезе триггеры не сработали.</span></div>');
  }
}
function sigPass(row){
  const tf=$('#sig-tf'),kind=$('#sig-kind'),side=$('#sig-side'),only=$('#sig-only-passed');
  if(tf&&tf.value&&row.tf!==tf.value)return false;
  if(kind&&kind.value&&row.kind!==kind.value)return false;
  if(side&&side.value&&row.side!==side.value)return false;
  if(only&&only.checked&&!(row.validation&&row.validation.passed))return false;
  return true;
}
function sigRender(){
  const d=SIG.data;if(!d)return;
  const fr=d.freshness||{};
  const hb=d.heartbeat||{};
  LAST.signal=fr; LAST.signalHeartbeat=hb;
  const st=fr.status||'unknown';
  const hbFailed=String(hb.status||'')==='error';
  const live=st==='ok'&&!hbFailed;
  setHeaderStatus(live,st==='ok'?(hbFailed?'сигнал · ошибка обновления':'сигнал · live')
    :st==='stale'?'сигнал · устарел':st==='error'?'сигнал · ошибка':'сигнал · ожидание');
  const badge=$('#sig-fresh');
  if(badge){badge.className='fresh '+(st==='ok'?'ok':st==='stale'?'stale':st==='error'?'error':'');
    badge.dataset.status=st;
    badge.title=fr.error||(fr.age_sec!=null?'Возраст среза: '+Math.round(fr.age_sec/60)+' мин':'Статус свежести paper-сигнала');
    badge.textContent=st==='ok'?'актуально':st==='stale'?'устарело':st==='error'?'ошибка обновления':'нет среза';}
  const warn=$('#sig-fresh-warn');
  if(warn){
    warn.hidden=(st==='ok'&&!hbFailed);
    warn.className='fresh-warn'+(st==='error'?' error':'');
    let title='';
    if(st==='error')title='Ошибка обновления paper-сигнала.';
    else if(st==='stale')title='Paper-сигнал устарел.';
    else if(st==='unknown')title='Нет данных о свежести paper-сигнала.';
    else if(hbFailed)title='Последняя попытка обновления не удалась.';
    setTxt('#sig-warn-title',title);
    const stamp=fr.as_of||fr.built_at;
    let text='Показан последний успешный срез'+(stamp?' от '+sigStamp(stamp):'')
      +(fr.age_sec!=null?' · '+Math.round(fr.age_sec/60)+' мин назад':'')+'. '
      +'Проверьте, что <code>scripts/signal_cron.sh</code> запускается каждые 15 минут и пишет <code>freshness.json</code>.';
    const err=(st==='error'?fr.error:'')||(hbFailed?hb.error:'');
    if(err)text+=' <span class="dim">'+esc(err)+'</span>';
    setHtml('#sig-warn-text',text);
  }
  setTxt('#sig-asof','срез '+sigStamp(d.as_of));
  setTxt('#sig-kpi-signals',(d.stats||{}).signals||0);
  setTxt('#sig-kpi-candidates',(d.stats||{}).candidates||0);
  setTxt('#sig-kpi-checked',(d.stats||{}).checked||0);
  const shownCand=(d.candidates||[]).length;
  const totalCand=Number((d.stats||{}).candidates||shownCand);
  setTxt('#sig-cand-count',totalCand>shownCand?`Показаны первые ${shownCand} из ${totalCand}.`:'');
  const prm=d.params||{},costs=prm.cost_rt_pct||{};
  const tfs=Array.isArray(d.timeframes)?d.timeframes:[];
  const tf=tfs[0]||'15m';
  const cost=costs[tf];
  setTxt('#sig-kpi-cost',cost==null?'—':Number(cost).toFixed(3)+'%');
  setTxt('#sig-cost-tf',tf+' × '+(prm.hold==null?4:prm.hold)+' баров');
  const fee=Number(prm.fee_side_pct||0),slip=Number(prm.slip_side_pct||0),fund=Number(prm.funding_day_pct||0);
  const rt=Object.entries(costs).map(([k,v])=>`<b>${esc(k)}</b> ${Number(v).toFixed(3)}%`).join(' · ')||'—';
  setHtml('#sig-cost-note','Paper-издержки: комиссия <b>'+fee.toFixed(3)+'%</b> + слиппедж <b>'
    +slip.toFixed(2)+'%</b> на сторону, funding <b>'+fund.toFixed(2)+'%</b>/день. Round-trip: '+rt
    +'. Комиссия и слиппедж вычитаются дважды, funding — за фактическое время удержания.');

  const cur=(d.signals||[]).filter(sigPass).map(r=>{
    const t=sigTest(r),v=r.validation||{};
    return `<tr><td><b>${esc(r.base)}</b><span class="dim"> · ${esc(r.symbol||'')}</span></td>`+
      `<td>${esc(r.tf)}</td><td>${esc(r.kind)}</td>`+
      `<td class="${r.side==='long'?'up':'down'}">${esc(r.side)}</td>`+
      `<td class="num">${sigPrice(r.entry)}</td><td class="num">${esc(r.hold_minutes)} мин</td>`+
      `<td class="num">${Number(r.cost_pct||0).toFixed(3)}%</td>`+
      `<td class="num ${altCls(t.exp_pct)}">${sigPct(t.exp_pct)}</td>`+
      `<td class="num dim">${sigPct(v.placebo_p95_pct)}</td>`+
      `<td class="num ${altCls((v.train||{}).exp_pct)}">${sigPct((v.train||{}).exp_pct)}</td>`+
      `<td class="num">${t.trades||0}</td><td class="dim">${esc(sigTime(r.bar_at))}</td>`+
      `<td><span class="badge ok">${esc(r.status||'paper')}</span></td></tr>`;
  }).join('');
  setHtml('#sig-current-body',cur||'<tr><td colspan="13" class="dim">Активных сигналов нет: триггеры не сработали или не прошли проверку</td></tr>');

  const cand=(d.candidates||[]).filter(r=>{
    const tf=$('#sig-tf'),kind=$('#sig-kind'),side=$('#sig-side');
    if(tf&&tf.value&&r.tf!==tf.value)return false;
    if(kind&&kind.value&&r.kind!==kind.value)return false;
    if(side&&side.value&&r.side!==side.value)return false;
    return true;
  }).map(r=>`<tr><td><b>${esc(r.base)}</b></td><td>${esc(r.tf)}</td><td>${esc(r.kind)}</td>`+
    `<td class="${r.side==='long'?'up':'down'}">${esc(r.side)}</td>`+
    `<td class="num">${sigPrice(r.entry)}</td>`+
    `<td class="num ${altCls(sigTest(r).exp_pct)}">${sigPct(sigTest(r).exp_pct)}</td>`+
    `<td>${esc(r.reject||'—')}</td><td class="dim">${esc(sigTime(r.bar_at))}</td></tr>`).join('');
  setHtml('#sig-candidates-body',cand||'<tr><td colspan="8" class="dim">Кандидатов нет</td></tr>');

  const hist=(d.history||[]).map(r=>`<tr><td><b>${esc(r.base)}</b></td><td>${esc(r.tf)}</td>`+
    `<td>${esc(r.kind)}</td><td class="${r.side==='long'?'up':'down'}">${esc(r.side)}</td>`+
    `<td class="num">${sigPrice(r.entry)}</td>`+
    `<td class="num ${altCls(sigTest(r).exp_pct)}">${sigPct(sigTest(r).exp_pct)}</td>`+
    `<td class="dim">${esc(sigTime(r.bar_at))}</td><td>${esc(r.status||'paper')}</td></tr>`).join('');
  setHtml('#sig-history-body',hist||'<tr><td colspan="8" class="dim">История пуста — дождитесь первого Signals-среза</td></tr>');
  sigLedger(d);
}
function sigLedger(d){
  const lg=d.ledger||{},s=lg.summary||{},w=lg.windows||{},p=lg.placebo||{};
  const avail=!!lg.available;
  const lf=lg.freshness||{},lfs=lf.status||'unknown';
  const lb=$('#sig-lg-fresh');
  if(lb){lb.className='fresh '+(lfs==='ok'?'ok':lfs==='stale'?'stale':lfs==='error'?'error':'');
    lb.dataset.status=lfs;
    lb.title=lf.error||'Свежесть paper-ledger';
    lb.textContent=lfs==='ok'?'ledger актуален':lfs==='stale'?'ledger устарел':lfs==='error'?'ledger: ошибка':'ledger: нет среза';}
  setTxt('#sig-lg-asof','срез '+sigStamp(lg.as_of));
  const w7=w['7d']||{},w30=w['30d']||{},all=w.all||{};
  const kpi=(id,v)=>{const el=$(id);if(el){el.textContent=avail?sigPct(v,2):'—';el.className='k-v '+(avail?altCls(v):'flat');}};
  kpi('#sig-lg-7d',w7.sum_net_pct);kpi('#sig-lg-30d',w30.sum_net_pct);
  kpi('#sig-lg-hit',null);kpi('#sig-lg-avg',all.avg_net_pct);
  const hit=$('#sig-lg-hit');
  if(hit){hit.textContent=avail?Number(all.hit_pct||0).toFixed(1)+'%':'—';hit.className='k-v '+(avail?altCls(all.hit_pct):'flat');}
  setTxt('#sig-lg-7d-n',(w7.trades||0)+' сделок');
  setTxt('#sig-lg-30d-n',(w30.trades||0)+' сделок');
  setTxt('#sig-lg-winloss',(all.wins||0)+' / '+(all.losses||0));
  setTxt('#sig-lg-counts',(s.closed||0)+' закрыто · '+(s.open||0)+' открыто');
  const pf=v=>v==null?'—':Number(v).toFixed(2);
  const win=[['7d','7 дней'],['30d','30 дней'],['all','Всё время']].map(([k,label])=>{
    const x=w[k]||{};
    return `<tr><td>${label}</td><td class="num">${x.trades||0}</td>`+
      `<td class="num">${Number(x.hit_pct||0).toFixed(1)}%</td>`+
      `<td class="num ${altCls(x.avg_net_pct)}">${sigPct(x.avg_net_pct)}</td>`+
      `<td class="num ${altCls(x.sum_net_pct)}">${sigPct(x.sum_net_pct)}</td>`+
      `<td class="num">${pf(x.profit_factor)}</td></tr>`;
  }).join('');
  setHtml('#sig-ledger-windows-body',win);
  const rows=[...(lg.closed||[]),...(lg.open||[])];
  const body=rows.map(r=>{
    const closed=r.status==='closed';
    const exitCell=closed?(r.exit==null?'—':sigPrice(r.exit))
      :(r.mark_price==null?'—':`<span class="dim" title="текущая цена до горизонта">${sigPrice(r.mark_price)}</span>`);
    const netVal=closed?r.net_pct:r.mark_net_pct;
    const netCell=closed?sigPct(r.net_pct)
      :(r.mark_net_pct==null?'—':`<span class="dim" title="mark-to-market, не реализовано">${sigPct(r.mark_net_pct)}</span>`);
    return `<tr><td><b>${esc(r.base||'—')}</b></td><td>${esc(r.tf||'—')}</td>`+
      `<td>${esc(r.kind||'—')}</td><td class="${r.side==='long'?'up':'down'}">${esc(r.side||'—')}</td>`+
      `<td class="num">${sigPrice(r.entry)}</td>`+
      `<td class="num">${exitCell}</td>`+
      `<td class="num ${altCls(r.gross_pct)}">${sigPct(r.gross_pct)}</td>`+
      `<td class="num ${altCls(netVal)}">${netCell}</td>`+
      `<td class="num ${altCls(r.mfe_pct)}">${sigPct(r.mfe_pct)}</td>`+
      `<td class="num ${altCls(r.mae_pct)}">${sigPct(r.mae_pct)}</td>`+
      `<td class="num">${r.bars_held||0}</td>`+
      `<td>${closed?`<span class="badge ${Number(r.net_pct)>0?'ok':'danger'}">closed</span>`
        :`<span class="badge">open · осталось ${r.remaining_bars||0}</span>`}</td>`+
      `<td class="dim">${esc((r.exit_at||'—').slice(5,16).replace('T',' '))}</td></tr>`;
  }).join('');
  setHtml('#sig-ledger-body',body||'<tr><td colspan="13" class="dim">Ledger ещё не собран: обновите сигнал, чтобы рассчитать исходы после горизонта.</td></tr>');
  let note;
  if(!avail)note='Ledger ещё не собран: обновите сигнал.';
  else if(p.p95_pct==null)note=`Placebo: ${p.note||'мало закрытых сделок для сравнения'}. Equity ${Number(s.equity_end==null?100:s.equity_end).toFixed(2)} · max DD ${Number(s.max_dd_pct||0).toFixed(2)}% · средний MFE ${sigPct(s.avg_mfe_pct)} · средний MAE ${sigPct(s.avg_mae_pct)}.`;
  else note=`Placebo (${p.draws||0} прогонов, случайные знаки на тех же движениях): p95 ${sigPct(p.p95_pct)} · факт ${sigPct(p.actual_pct)} · перцентиль ${p.percentile==null?'—':p.percentile}. Equity ${Number(s.equity_end==null?100:s.equity_end).toFixed(2)} · max DD ${Number(s.max_dd_pct||0).toFixed(2)}% · средний MFE ${sigPct(s.avg_mfe_pct)} · средний MAE ${sigPct(s.avg_mae_pct)}.`;
  setTxt('#sig-ledger-placebo',note);
}
function sigNotify(signals){
  let seen=null;
  try{seen=JSON.parse(localStorage.getItem(SIG_SEEN)||'null');}catch(e){}
  const first=!Array.isArray(seen);
  seen=first?[]:seen;
  const fresh=(signals||[]).filter(r=>!seen.includes(r.id));
  if(!first&&fresh.length){
    fresh.slice(0,4).forEach(r=>toast(`СИГНАЛ ${r.base} ${String(r.side).toUpperCase()} · ${r.tf} · ${r.kind}`,'ok'));
    chime('warn');
  }
  localStorage.setItem(SIG_SEEN,JSON.stringify((signals||[]).map(r=>r.id).concat(seen).slice(0,120)));
}
async function sigLoad(){
  if(SIG.busy||paused||(document.hidden&&SIG.data))return;
  SIG.busy=true;
  try{
    const res=await fetch('/api/signal');
    if(!res.ok)throw new Error('HTTP '+res.status);
    SIG.data=await res.json();
    sigRender();
    renderSignalSide();
    sigNotify(SIG.data.signals||[]);
  }catch(e){
    const job=$('#sig-job');if(job){job.className='sig-job err';job.textContent='Ошибка загрузки: '+e.message;}
    if(!SIG.data)setHeaderStatus(false,'сигнал · ошибка загрузки');
    renderSignalSide(e.message);
  }finally{SIG.busy=false;}
}
function sigPollJob(){
  const id=SIG.job;if(!id)return;
  const iv=setInterval(async()=>{
    try{
      const d=await (await fetch('/api/research/job/'+encodeURIComponent(id))).json();
      if(d.status==='running')return;
      clearInterval(iv);SIG.job=null;
      const b=$('#sig-run');if(b)b.disabled=false;
      const job=$('#sig-job');
      if(d.status==='done'){
        if(job){job.className='sig-job ok';job.textContent='обновлено · '+((d.result||{}).as_of||'');}
        sigLoad();
      }else if(job){job.className='sig-job err';job.textContent='ошибка: '+(d.error||'пересчёт');}
    }catch(e){
      clearInterval(iv);SIG.job=null;
      const b=$('#sig-run');if(b)b.disabled=false;
      setTxt('#sig-job','Ошибка опроса задачи: '+e.message);
    }
  },2000);
}
async function sigRun(){
  const b=$('#sig-run');if(b)b.disabled=true;
  const job=$('#sig-job');if(job){job.className='sig-job running';job.textContent='пересчёт сигнала…';}
  try{
    const res=await fetch('/api/signal/run',{method:'POST'});
    const d=await res.json();
    if(!res.ok)throw new Error(d.error||'HTTP '+res.status);
    SIG.job=d.job;sigPollJob();
  }catch(e){
    if(b)b.disabled=false;
    if(job){job.className='sig-job err';job.textContent='Ошибка: '+e.message;}
  }
}
function bindSignal(){
  if(!$('#sig-current'))return;
  on('#sig-tf','change',sigRender);
  on('#sig-kind','change',sigRender);
  on('#sig-side','change',sigRender);
  on('#sig-only-passed','change',sigRender);
  on('#sig-run','click',sigRun);
  sigLoad();
  setInterval(sigLoad,60000);
}
/* ================= live-радар альтов ================= */
const CRL={root:null,q:'',tag:'',sort:'qvol_24h_m',order:'desc',min:0,limit:60,
           timer:null,busy:false,lastError:''};
function crlInitState(){
  const root=$('#crypto-live'); if(!root)return false;
  CRL.q=root.dataset.q||'';
  CRL.tag=root.dataset.tag||'';
  CRL.sort=root.dataset.sort||'qvol_24h_m';
  CRL.order=root.dataset.order||'desc';
  CRL.min=Number(root.dataset.minQvol||0)||0;
  CRL.limit=Number(root.dataset.limit||60)||60;
  return true;
}
function crlUrl(){
  const p=new URLSearchParams({q:CRL.q,tag:CRL.tag,sort:CRL.sort,order:CRL.order,
    min_qvol:String(CRL.min),limit:String(CRL.limit)});
  return '/frag/crypto_live?'+p.toString();
}
async function crlLoad(){
  if(!CRL.root||CRL.busy||paused||document.hidden)return;
  CRL.busy=true;
  const box=$('#crypto-live-box');
  const wrap=box?box.querySelector('.crl-table-wrap'):null;
  const scrollTop=wrap?wrap.scrollTop:0, scrollLeft=wrap?wrap.scrollLeft:0;
  try{
    const r=await fetch(crlUrl(),{cache:'no-store'});
    if(!r.ok)throw new Error('HTTP '+r.status);
    if(!box)return;
    box.innerHTML=await r.text();
    const nw=box.querySelector('.crl-table-wrap');
    if(nw){nw.scrollTop=scrollTop;nw.scrollLeft=scrollLeft;}
    const st=$('#crl-status');
    if(st)setTxt('#crl-cnt',(st.dataset.shown||'0')+' / '+(st.dataset.total||'0')+' пар');
    CRL.lastError='';
  }catch(e){
    // Не спамим тостом на каждом цикле: только при смене ошибки.
    if(CRL.lastError!==e.message){CRL.lastError=e.message;toast('Радар: '+e.message,'err');}
  }finally{CRL.busy=false;}
}
function bindCryptoLive(){
  if(!crlInitState())return;
  CRL.root=$('#crypto-live');
  const q=$('#crl-q');
  if(q){
    let t=null;
    q.addEventListener('input',()=>{clearTimeout(t);t=setTimeout(()=>{CRL.q=q.value.trim();crlLoad();},260);});
    q.addEventListener('keydown',e=>{if(e.key==='Escape'){q.value='';CRL.q='';crlLoad();}});
  }
  on('#crl-min','change',e=>{CRL.min=Number(e.target.value)||0;crlLoad();});
  on('#crl-limit','change',e=>{CRL.limit=Number(e.target.value)||60;crlLoad();});
  const box=$('#crypto-live-box');
  if(box)box.addEventListener('click',e=>{
    const chip=e.target.closest('[data-crl-tag]');
    if(chip){
      const tag=chip.dataset.crlTag||'';
      CRL.tag=(tag&&tag!==CRL.tag)?tag:'';
      crlLoad();return;
    }
    const th=e.target.closest('[data-crl-sort]');
    if(th){
      const key=th.dataset.crlSort;
      if(CRL.sort===key)CRL.order=CRL.order==='desc'?'asc':'desc';
      else{CRL.sort=key;CRL.order='desc';}
      crlLoad();
    }
  });
  crlLoad();
  if(CRL.timer)clearInterval(CRL.timer);
  CRL.timer=setInterval(()=>{if(!document.hidden)crlLoad();},12000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)crlLoad();});
}
/* ================= пайплайн данных ================= */
const PL={busy:false,timer:null,lastError:''};
function plBadge(o){
  const pill=$('#pipe-pill');if(!pill)return;
  const status=String((o||{}).status||'');
  const known=['ok','running','stale','error'].includes(status)?status:'';
  pill.className='pipe-pill'+(known?' '+known:'');
  setTxt('#pipe-pill-t',(o||{}).label||'Сбор: —');
  const running=Number((o||{}).running||0),fresh=Number((o||{}).fresh||0),jobs=Number((o||{}).jobs||0);
  pill.title=`${(o||{}).label||'Пайплайн'} · в работе ${running} · свежих ${fresh}/${jobs}`;
}
async function plLoad(){
  if(PL.busy||paused||document.hidden)return;
  PL.busy=true;
  try{
    const box=$('#pipeline-box');
    const reqs=[fetch('/api/pipeline',{cache:'no-store'})];
    if(box)reqs.push(fetch('/frag/pipeline',{cache:'no-store'}));
    const res=await Promise.all(reqs);
    const jr=res[0];
    if(!jr.ok)throw new Error('HTTP '+jr.status);
    const d=await jr.json();
    plBadge(d.overall||{});
    if(box){
      const fr=res[1];
      if(!fr||!fr.ok)throw new Error('HTTP '+(fr?fr.status:'—'));
      box.innerHTML=await fr.text();
    }
    PL.lastError='';
  }catch(e){
    if(PL.lastError!==e.message){
      PL.lastError=e.message;
      const pill=$('#pipe-pill');
      if(pill){pill.className='pipe-pill error';setTxt('#pipe-pill-t','Сбор: нет связи');pill.title='Пайплайн: '+e.message;}
    }
  }finally{PL.busy=false;}
}
function bindPipeline(){
  if(!has('#pipe-pill')&&!has('#pipeline-box'))return;
  plLoad();
  if(PL.timer)clearInterval(PL.timer);
  PL.timer=setInterval(()=>{if(!document.hidden)plLoad();},10000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)plLoad();});
}
/* ================= документация ================= */
function bindDocs(){
  const input=$('#doc-search'); if(!input)return;
  const cards=$$('.doc-card');
  const apply=()=>{
    const q=input.value.trim().toLowerCase();
    const chip=$('.doc-chip.on'), cat=chip?chip.dataset.cat:'all';
    cards.forEach(c=>{
      const ok=(cat==='all'||c.dataset.cat===cat)&&(!q||c.dataset.search.includes(q));
      c.classList.toggle('doc-hidden',!ok);
    });
    setTxt('#doc-count',cards.filter(c=>!c.classList.contains('doc-hidden')).length+' документов');
  };
  input.addEventListener('input',apply);
  $$('.doc-chip').forEach(b=>b.addEventListener('click',()=>{
    $$('.doc-chip').forEach(x=>x.classList.remove('on'));b.classList.add('on');apply();}));
  apply();
}
/* ================= старт ================= */
try{
  const io=new IntersectionObserver(es=>es.forEach(e=>{if(e.isIntersecting)e.target.classList.add('in');}),{threshold:.08});
  $$('.reveal').forEach(e=>io.observe(e));
}catch(e){ $$('.reveal').forEach(e=>e.classList.add('in')); }
setTimeout(()=>$$('.reveal').forEach(e=>e.classList.add('in')),1200);
setInterval(()=>setTxt('#clock',new Date().toLocaleTimeString('ru-RU')),1000);
$$('#navlinks a').forEach(a=>a.classList.toggle('active',a.dataset.nav===document.body.dataset.page));
document.documentElement.dataset.theme=localStorage.getItem('kz.theme')||'dark';
setTxt('#sound',sound?'🔔':'🔕'); toggle('#sound','off',!sound);
if(IS_CORP){const sp=$('#f-kind option[value="spread"]');if(sp)sp.remove();setVal('#f-kind','ytm');}
if(IS_CRYPTO){setVal('#f-kind','spread');setVal('#f-val',S.spread);}
syncLabels(); renderViews(); bindDocs(); bindResearchRun(); bindForecast(); bindAltStats(); bindSignal(); bindCryptoLive(); bindPipeline(); restart();
window.addEventListener('load',()=>tick(true));
setTimeout(()=>tick(true),120);
