/* Общий JS терминала: настройки, опрос /api/state, фрагменты, drawer.
   Все привязки и обновления DOM безвредны на страницах, где нет нужных блоков. */
/* ================= состояние и утилиты ================= */
const DEF={horizon:15,metric:'ytm',budget:100000,account:'iis',minturn:5,spread:.01,commission:.05,
           mode:'ytm',rungs:0,interval:30,q:'',sort:'ytm',dir:'desc',watch:false};
let S=Object.assign({},DEF,JSON.parse(localStorage.getItem('kz.settings')||'{}'));
// Миграция: старый сохранённый порог 0.5% недостижим при новых демо-комиссиях.
if(S.spread===0.5) S.spread=0.01;
let paused=false, sound=localStorage.getItem('kz.sound')!=='0', lastEvent=0, timer=null, busy=false, sel=new Set();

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
function save(){localStorage.setItem('kz.settings',JSON.stringify(S));}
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
    const st=await (await fetch('/api/state?'+qs())).json();
    paint(st);
    const targets=[
      ['/frag/ofz?'+qs(),'#ofz-table'], ['/frag/crypto?'+qs(),'#crypto-table'],
      ['/frag/calc?'+qs(),'#calc-box'], ['/frag/ladder?'+qs(),'#ladder-box']
    ].filter(([,t])=>has(t));
    await Promise.all(targets.map(([u,t])=>swap(u,t)));
    bindTable();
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
function paint(st){
  const live=st.mode==='live';
  const status=$('#status'); if(status)status.className='status'+(live?'':' demo')+(paused?' paused':'');
  setTxt('#status-t',paused?'пауза':(live?'живые данные':'демо-данные'));
  const so=$('#src-ofz'), sc=$('#src-crypto');
  if(so){so.textContent='ОФЗ: '+(st.ofz_error?'посевные данные':'Мосбиржа ISS · TQOB');so.className='badge '+(st.ofz_error?'warn':'ok');}
  if(sc){sc.textContent='Крипта: '+(st.crypto_error?'посевные данные':st.exchanges.join(', '));sc.className='badge '+(st.crypto_error?'warn':'ok');}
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
  drawCurve(st.curve);
  renderWatch(st.watchlist); renderAlerts(st.alerts); renderEvents(st.events);
  fillTargets(st);
  /* лента */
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
  const top=st.events[0];
  if(top&&top.id>lastEvent){ if(lastEvent){ toast(top.msg,top.level==='ok'?'ok':top.level==='warn'?'warn':'info'); chime(top.level);} lastEvent=top.id; }
}
function drawCurve(pts){
  const box=$('#curve-box'); if(!box)return;
  if(!pts||!pts.length){box.innerHTML='<div class="empty"><b>Нет данных</b></div>';return;}
  const W=1000,H=330,pl=54,pr=18,pt=18,pb=40;
  const xs=pts.map(p=>p.x),ys=pts.map(p=>p.y);
  const xmax=Math.max(16,Math.ceil(Math.max(...xs))),xmin=0;
  const ymin=Math.floor(Math.min(...ys)*2)/2-.5,ymax=Math.ceil(Math.max(...ys)*2)/2+.5;
  const X=v=>pl+(v-xmin)/(xmax-xmin)*(W-pl-pr), Y=v=>H-pb-(v-ymin)/(ymax-ymin)*(H-pt-pb);
  const col=d=>d>=45?'#f5b544':d>=30?'#ff8a3d':d>=20?'#ff3d81':d>=10?'#22d3ee':d>=5?'#a3e635':'#8b5cf6';
  let g='';
  for(let v=Math.ceil(ymin);v<=ymax;v+=.5){g+=`<line x1="${pl}" y1="${Y(v).toFixed(1)}" x2="${W-pr}" y2="${Y(v).toFixed(1)}" stroke="currentColor" opacity=".09"/>
    <text x="${pl-9}" y="${(Y(v)+4).toFixed(1)}" text-anchor="end" font-size="11" fill="currentColor" opacity=".55" font-family="monospace">${v.toFixed(1)}%</text>`;}
  for(let v=0;v<=xmax;v+=2){g+=`<line x1="${X(v).toFixed(1)}" y1="${pt}" x2="${X(v).toFixed(1)}" y2="${H-pb}" stroke="currentColor" opacity=".06"/>
    <text x="${X(v).toFixed(1)}" y="${H-pb+20}" text-anchor="middle" font-size="11" fill="currentColor" opacity=".55" font-family="monospace">${v} лет</text>`;}
  const sorted=[...pts].sort((a,b)=>a.x-b.x);
  const line=sorted.map((p,i)=>(i?'L':'M')+X(p.x).toFixed(1)+' '+Y(p.y).toFixed(1)).join(' ');
  const dots=pts.map(p=>`<circle class="pt" cx="${X(p.x).toFixed(1)}" cy="${Y(p.y).toFixed(1)}" r="${p.d>=45?7:5}" fill="${col(p.d)}" opacity=".92"
      data-n="${esc(p.name)}" data-y="${p.y}" data-x="${p.x}" data-d="${p.d}" data-s="${p.secid}" style="cursor:pointer"/>`).join('');
  const labels=sorted.filter(p=>p.d>=40||p.y>=16.9).slice(0,7).map(p=>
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
function renderAlerts(list){
  const el=$('#al'); if(!el)return;
  if(!list.length){el.innerHTML='<div class="empty"><b>Нет оповещений</b><span>Создайте условие ниже.</span></div>';return;}
  el.innerHTML=list.map(a=>`<div class="al-item"><span class="k ${a.kind}">${a.kind}</span>
    <span class="txt">${esc(a.target.replace('SU','').replace('RMFS4','').replace('RMFS',''))} ${a.op==='gte'?'≥':'≤'} ${a.value}${a.note?' · '+esc(a.note):''}</span>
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
function fillTargets(st){
  const sel=$('#f-target'), kind=$('#f-kind'); if(!sel||!kind)return;
  const cur=sel.value, k=kind.value;
  const opts=k==='spread'?st.symbols:st.curve.map(c=>c.secid);
  sel.innerHTML=opts.map(o=>`<option value="${o}">${k==='spread'?o:o.replace('SU','ОФЗ ').replace(/RMFS\d/,'')}</option>`).join('');
  if(opts.includes(cur))sel.value=cur;
}
/* ================= таблица: выбор, звёзды, сортировка ================= */
function bindTable(){
  if(!has('#ofz-table')&&!has('#ladder-box'))return;
  $$('#ofz-table th[data-sort]').forEach(th=>th.onclick=()=>{
    const k=th.dataset.sort; if(S.sort===k)S.dir=S.dir==='desc'?'asc':'desc'; else{S.sort=k;S.dir='desc';}
    setVal('#s-sort',k); save(); syncLabels(); tick(true);});
  $$('#ofz-table .star').forEach(b=>b.onclick=async e=>{e.stopPropagation();
    const id=b.dataset.watch,on=!b.classList.contains('on');
    b.classList.toggle('on',on);
    await fetch('/api/watch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({secid:id})});
    toast(on?'Добавлено в наблюдение':'Снято с наблюдения',on?'ok':'warn',
      on?async()=>{await fetch('/api/watch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({secid:id})});tick(true);}:null);
    const st=await (await fetch('/api/state?'+qs())).json(); renderWatch(st.watchlist);});
  $$('#ofz-table tr.row').forEach(tr=>{
    tr.onclick=e=>{if(e.target.closest('.star')||e.target.closest('.chk'))return;openDrawer(tr.dataset.secid);};
    tr.onkeydown=e=>{if(e.key==='Enter')openDrawer(tr.dataset.secid);};});
  $$('#ofz-table .chk').forEach(c=>c.onchange=()=>{c.checked?sel.add(c.dataset.secid):sel.delete(c.dataset.secid);syncBulk();});
  const all=$('#chk-all'); if(all)all.onchange=()=>{$$('#ofz-table .chk').forEach(c=>{c.checked=all.checked;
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
on('#bulk-clear','click',()=>{sel.clear();$$('#ofz-table .chk').forEach(c=>c.checked=false);syncBulk();});
/* ================= карточка выпуска ================= */
let drSec=null;
async function openDrawer(secid){
  drSec=secid; toggle('#scrim','on',true); toggle('#drawer','on',true); setAttr('#drawer','aria-hidden','false');
  setHtml('#dr-b','<div class="skel"></div><div class="skel" style="width:70%"></div>');
  const d=await (await fetch('/api/bond/'+secid+'?'+qs())).json();
  if(d.error){setHtml('#dr-b','<div class="empty"><b>Выпуск не найден</b></div>');return;}
  const b=d.bond, R=d.regular, I=d.iis;
  setTxt('#dr-t',b.name); setTxt('#dr-s',b.secid+' · '+b.isin);
  const hist=d.hist.map(h=>h.ytm);
  const cells=[['Цена',b.price.toFixed(2)+'%'],['YTM',b.ytm.toFixed(2)+'%'],['Дисконт',b.discount.toFixed(1)+'%'],
    ['Купон',b.coupon.toFixed(2)+' ₽'],['НКД',b.accrued.toFixed(2)+' ₽'],['Полная цена',nf(b.full_price)+' ₽'],
    ['Погашение',b.maturity],['Срок',b.years.toFixed(1)+' лет'],['До купона',b.days_to_coupon+' дн'],['Оборот',(b.turnover/1e6).toFixed(0)+' млн']];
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
on('#dr-alert','click',async()=>{if(!drSec)return;const b=await (await fetch('/api/bond/'+drSec+'?'+qs())).json();
  await fetch('/api/alerts',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind:'ytm',target:drSec,op:'gte',value:+(b.bond.ytm+.4).toFixed(2),note:'из карточки'})});
  toast('Оповещение создано','ok');tick(true);});
on('#dr-calc','click',()=>{closeDrawer();const c=$('#calc');if(c)c.scrollIntoView({behavior:'smooth'});else location.href='/ofz';tick(true);});
/* ================= пульт ================= */
function syncLabels(){
  setTxt('#l-hor',S.horizon+' лет'); setTxt('#l-bud',nf(S.budget)+' ₽');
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
  setAttr('#b-csv','href','/export.csv?'+qs());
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
on('#b-reset','click',()=>{S=Object.assign({},DEF);save();syncLabels();tick(true);toast('Настройки сброшены','info');});
on('#b-rand','click',()=>{S.horizon=[7,10,15,20][Math.floor(Math.random()*4)];
  S.metric=['ytm','discount','score'][Math.floor(Math.random()*3)];
  S.budget=(Math.floor(Math.random()*10)+1)*100000; S.minturn=[0,5,20,50][Math.floor(Math.random()*4)];
  S.mode=['ytm','flat','par','none'][Math.floor(Math.random()*4)]; S.spread=+(Math.random()*1.5).toFixed(2);
  save();syncLabels();tick(true);toast('Случайный сценарий применён','info');});
on('#b-json','click',async()=>{const d=await (await fetch('/api/ofz?'+qs())).json();
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(d,null,2)],{type:'application/json'}));
  a.download='ofz.json';a.click();toast('JSON выгружен','ok');});
on('#refresh','click',()=>tick(true));
on('#reconnect','click',async()=>{toast('Переподключение…','info');const r=await (await fetch('/api/reconnect',{method:'POST'})).json();
  toast(r.mode==='live'?'Живые данные получены':'Сеть недоступна — демо-режим',r.mode==='live'?'ok':'warn');tick(true);});
on('#pause','click',()=>{paused=!paused;setTxt('#pause',paused?'▶':'⏸');toggle('#pause','off',paused);
  toast(paused?'Опрос приостановлен':'Опрос возобновлён','info');tick(true);});
on('#sound','click',()=>{sound=!sound;localStorage.setItem('kz.sound',sound?'1':'0');
  setTxt('#sound',sound?'🔔':'🔕');toggle('#sound','off',!sound);if(sound)chime('info');});
on('#theme','click',()=>{const t=document.documentElement.dataset.theme==='dark'?'light':'dark';
  document.documentElement.dataset.theme=t;localStorage.setItem('kz.theme',t);tick(true);});
on('#f-kind','change',async()=>{const st=await (await fetch('/api/state?'+qs())).json();fillTargets(st);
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
      S=Object.assign({},DEF,v.s);save();syncLabels();tick(true);toast('Вид «'+v.name+'» применён','info');};
    box.appendChild(c);});
}
on('#b-save','click',()=>{const name=prompt('Название вида:','Горизонт '+S.horizon+' · '+S.metric);if(!name)return;
  const a=views();a.push({name,s:Object.assign({},S)});localStorage.setItem('kz.views',JSON.stringify(a));renderViews();toast('Вид сохранён','ok');});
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
syncLabels(); renderViews(); bindDocs(); restart();
window.addEventListener('load',()=>tick(true));
setTimeout(()=>tick(true),120);
