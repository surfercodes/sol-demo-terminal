(()=>{
const replayRoot=document.getElementById('tradeReplay'),tradeId=replayRoot?.dataset.trade;
const $r=id=>document.getElementById(id);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const usd=v=>v==null||!Number.isFinite(Number(v))?'—':Number(v)>=1?'$'+Number(v).toLocaleString(undefined,{maximumFractionDigits:4}):'$'+Number(v).toPrecision(5);
const moneySol=v=>(Number(v)>=0?'+':'')+Number(v||0).toFixed(4)+' demo SOL';
const chartPrice=v=>v>=1000?'$'+v.toLocaleString(undefined,{maximumFractionDigits:0}):v>=1?'$'+v.toLocaleString(undefined,{maximumFractionDigits:2}):'$'+v.toPrecision(3);
const tokenAmount=v=>Number(v||0).toLocaleString(undefined,{maximumFractionDigits:3});
const reducedMotion=window.matchMedia?.('(prefers-reduced-motion: reduce)').matches||false;
let replayData=null,chartState=null,isPlaying=false,pendingMarketData=null,isLoading=false;

function svgTime(ts){return new Date(ts*1000).toLocaleString(undefined,{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});}
function eventDescription(event,d,index,total){
  const symbol=d.symbol||'tokens',amount=`${tokenAmount(event.tokens)} ${symbol}`;
  if(event.side==='buy')return `BOUGHT · ${amount} · ${usd(event.price_usd)}`;
  const pct=event.sold_pct==null?'':` · ${Number(event.sold_pct).toFixed(0)}% of open position`;
  const final=index===total-1&&d.closed;
  return `${final?'FINAL SELL':'SOLD'} · ${amount}${pct} · ${usd(event.price_usd)}`;
}
function setMoment(text,active=true){
  const box=$r('rpMoment');if(!box)return;
  box.classList.remove('is-active');$r('rpMomentText').textContent=text;
  if(active){void box.offsetWidth;box.classList.add('is-active');}
}
function validCandle(c){return c&&Number.isFinite(Number(c.t))&&[c.o,c.h,c.l,c.c].every(v=>Number.isFinite(Number(v))&&Number(v)>0);}

function draw(d){
  const events=(d.fills||[]).filter(e=>Number.isFinite(Number(e.ts))&&Number(e.price_usd)>0);
  const graph=$r('rpGraph');
  if(!events.length){
    graph.innerHTML='<div class="replay-chart-empty"><b>No recorded fill path</b><span>This trade has a summary, but not enough saved fills to draw its journey.</span></div>';
    return;
  }
  const firstTs=Number(events[0].ts),lastTs=Number(events[events.length-1].ts);
  const startTs=Math.min(firstTs,lastTs),endTs=Math.max(firstTs,lastTs);
  const span=Math.max(1,endTs-startTs),left=62,right=506,top=23,bottom=184;
  const xOf=ts=>left+Math.min(1,Math.max(0,(Number(ts)-startTs)/span))*(right-left);
  const bars=(d.candles||[]).filter(validCandle).filter(c=>Number(c.t)>=startTs&&Number(c.t)<=endTs);
  const values=[];
  bars.forEach(c=>values.push(Number(c.l),Number(c.h)));
  events.forEach(e=>values.push(Number(e.price_usd)));
  let min=Math.min(...values),max=Math.max(...values);
  if(!Number.isFinite(min)||!Number.isFinite(max)){
    graph.innerHTML='<div class="replay-chart-empty"><b>Price history unavailable</b><span>Recorded fill details are still shown below.</span></div>';
    return;
  }
  const pad=max===min?max*.08:(max-min)*.12;
  min=Math.max(Number.MIN_VALUE,min-pad);max+=pad;
  const yOf=v=>bottom-((Number(v)-min)/(max-min))*(bottom-top);
  const points=[
    ...bars.map(c=>({t:Number(c.t),v:Number(c.c),rank:0})),
    ...events.map((e,i)=>({t:Number(e.ts),v:Number(e.price_usd),rank:1,fillIndex:i}))
  ].sort((a,b)=>a.t-b.t||a.rank-b.rank||(a.fillIndex??0)-(b.fillIndex??0));
  const gapLimit=bars.length&&Number(d.bar_seconds)>0?Number(d.bar_seconds)*3:Infinity;
  let hasDataGap=false;
  const path=points.map((p,i)=>{
    const gap=i>0&&p.t-points[i-1].t>gapLimit;
    if(gap)hasDataGap=true;
    return `${i===0||gap?'M':'L'} ${xOf(p.t).toFixed(2)} ${yOf(p.v).toFixed(2)}`;
  }).join(' ');
  const area=points.length>1&&!hasDataGap?`${path} L ${xOf(points[points.length-1].t).toFixed(2)} ${bottom} L ${xOf(points[0].t).toFixed(2)} ${bottom} Z`:'';
  const candleSpace=bars.length>1?(right-left)/(bars.length-1):9;
  const candleWidth=Math.max(2,Math.min(8,candleSpace*.58));
  const candles=bars.map(c=>{
    const x=xOf(c.t),yo=yOf(c.o),yc=yOf(c.c),yHigh=yOf(c.h),yLow=yOf(c.l),up=c.c>=c.o;
    const bodyY=Math.min(yo,yc),bodyH=Math.max(1.4,Math.abs(yc-yo));
    return `<g class="replay-candle ${up?'is-up':'is-down'}"><path d="M${x.toFixed(2)} ${yHigh.toFixed(2)}V${yLow.toFixed(2)}"/><rect x="${(x-candleWidth/2).toFixed(2)}" y="${bodyY.toFixed(2)}" width="${candleWidth.toFixed(2)}" height="${bodyH.toFixed(2)}" rx="1"/></g>`;
  }).join('');
  const ticks=[0,1,2,3].map(i=>{
    const y=top+i*(bottom-top)/3,p=max-i*(max-min)/3;
    return `<text class="replay-y-label" x="5" y="${(y+3).toFixed(1)}">${esc(chartPrice(p))}</text>`;
  }).join('');
  const markers=events.map((e,i)=>{
    const x=xOf(e.ts),y=yOf(e.price_usd),buy=e.side==='buy';
    return `<g class="replay-fill-marker ${buy?'is-buy':'is-sell'}" data-event-index="${i}" transform="translate(${x.toFixed(2)} ${y.toFixed(2)})"><circle r="7"/><text x="0" y="2.8">${buy?'B':'S'}</text></g>`;
  }).join('');
  const startLabel=svgTime(startTs),endLabel=svgTime(endTs);
  graph.innerHTML=`<svg viewBox="0 0 520 210" preserveAspectRatio="none" role="img" aria-label="${bars.length?'Historical market candles':'Recorded buy and sell fills'} with an animated position replay"><defs><linearGradient id="replayArea" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#8ce8b4" stop-opacity=".20"/><stop offset="1" stop-color="#8ce8b4" stop-opacity="0"/></linearGradient><clipPath id="replayClip"><rect id="rpReveal" x="${left}" y="${top-8}" width="${right-left}" height="${bottom-top+16}"/></clipPath></defs><g class="replay-grid"><path d="M${left} ${top}H${right}M${left} ${top+(bottom-top)/3}H${right}M${left} ${top+2*(bottom-top)/3}H${right}M${left} ${bottom}H${right}"/></g>${ticks}<g clip-path="url(#replayClip)">${candles}${area?`<path class="replay-area" d="${area}" fill="url(#replayArea)"/>`:''}${path?`<path class="replay-line" d="${path}"/>`:''}</g>${markers}<circle id="rpCursor" class="replay-cursor" cx="${xOf(events[0].ts).toFixed(2)}" cy="${yOf(events[0].price_usd).toFixed(2)}" r="4"/></svg><div class="replay-axis"><span>BUY · ${esc(startLabel)}</span><small>${bars.length?'REAL POOL CANDLES':'RECORDED FILLS'}</small><span>FINAL SELL · ${esc(endLabel)}</span></div>`;
  chartState={left,right,startTs,endTs,span,xOf,yOf,points,events};
  setReveal(right);moveCursor(events[0].ts,events[0].price_usd);
}

function setReveal(x){
  const clip=$r('rpReveal');if(!clip||!chartState)return;
  clip.setAttribute('width',Math.max(0,Math.min(chartState.right-chartState.left,x-chartState.left)));
}
function moveCursor(ts,priceOverride){
  if(!chartState)return;
  const cursor=$r('rpCursor');if(!cursor)return;
  const points=chartState.points;if(!points.length)return;
  let before=points[0],after=points[points.length-1];
  for(let i=1;i<points.length;i++)if(points[i].t>=ts){before=points[i-1];after=points[i];break;}
  const ratio=after.t===before.t?1:Math.min(1,Math.max(0,(ts-before.t)/(after.t-before.t)));
  const price=Number.isFinite(Number(priceOverride))?Number(priceOverride):before.v+(after.v-before.v)*ratio;
  cursor.setAttribute('cx',chartState.xOf(ts));cursor.setAttribute('cy',chartState.yOf(price));
}
function revealAt(ts,price){setReveal(chartState.xOf(ts));moveCursor(ts,price);}
function wait(ms){return new Promise(resolve=>window.setTimeout(resolve,reducedMotion?0:ms));}
function animateTo(ts,duration){
  if(reducedMotion){revealAt(ts);return Promise.resolve();}
  const from=chartState.currentTs??chartState.startTs,to=Number(ts),started=performance.now();
  return new Promise(resolve=>{
    const tick=now=>{
      const p=Math.min(1,(now-started)/duration),eased=1-Math.pow(1-p,3),at=from+(to-from)*eased;
      revealAt(at);chartState.currentTs=at;
      if(p<1)requestAnimationFrame(tick);else resolve();
    };requestAnimationFrame(tick);
  });
}
function activateMarker(index){
  document.querySelectorAll('.replay-fill-marker').forEach(node=>node.classList.remove('is-current'));
  const node=document.querySelector(`.replay-fill-marker[data-event-index="${index}"]`);
  if(node)node.classList.add('is-current');
}
async function playReplay(){
  if(!replayData||!chartState||isPlaying)return;
  const events=chartState.events;isPlaying=true;
  const button=$r('rpPlay');button.disabled=true;button.textContent='Playing…';
  chartState.currentTs=chartState.startTs;setReveal(chartState.left);moveCursor(chartState.startTs);
  document.querySelectorAll('.replay-fill-marker').forEach(node=>node.classList.remove('is-current'));
  $r('rpProgress').style.width='0%';
  for(let i=0;i<events.length;i++){
    const event=events[i],x=chartState.xOf(event.ts);
    await animateTo(event.ts,i===0?240:440);
    revealAt(event.ts,event.price_usd);activateMarker(i);
    setMoment(eventDescription(event,replayData,i,events.length));
    $r('rpProgress').style.width=`${Math.round((i+1)/events.length*100)}%`;
    $r('rpProgressLabel').textContent=`Fill ${i+1} of ${events.length}`;
    await wait(event.side==='buy'?430:(i===events.length-1?680:610));
  }
  const finalText=replayData.closed?`POSITION CLOSED · ${moneySol(replayData.pnl_sol)} realized`:'END OF ACTIVITY · position remains open';
  if(pendingMarketData){replayData=pendingMarketData;pendingMarketData=null;draw(replayData);$r('rpDisclaimer').textContent=replayData.disclaimer||'Real pool candles with recorded simulated fills.';revealAt(chartState.endTs,chartState.events[chartState.events.length-1]?.price_usd);activateMarker(chartState.events.length-1);}
  setMoment(finalText);$r('rpProgressLabel').textContent=replayData.closed?'Position fully sold':'Open position';
  $r('rpProgress').style.width='100%';
  button.disabled=false;button.textContent='↻ Replay position';isPlaying=false;
}

function render(d){
  replayData=d;
  $r('rpTitle').textContent=(d.symbol||'TOKEN')+' · position replay';
  $r('rpBy').textContent='By '+d.display_name+' (@'+d.username+') · '+(d.closed?'fully sold':'latest recorded activity')+' · '+new Date(d.ts*1000).toLocaleString();
  const hasPnl=d.pnl_sol!=null,pnl=Number(d.pnl_sol||0);
  $r('rpOutcome').textContent=hasPnl?moneySol(pnl):'P&L unavailable';
  $r('rpOutcome').className=hasPnl?(pnl>=0?'up':'dn'):'';
  $r('rpEntry').textContent=usd(d.entry_price_usd);$r('rpExit').textContent=usd(d.exit_price_usd);
  $r('rpEntryMc').textContent=d.entry_mcap==null?'Entry market cap unavailable':'$'+Number(d.entry_mcap).toLocaleString()+' MC';
  $r('rpExitMc').textContent=d.exit_mcap==null?'Exit market cap unavailable':'$'+Number(d.exit_mcap).toLocaleString()+' MC';
  const ret=d.pnl_pct==null?'—':`${Number(d.pnl_pct)>=0?'+':''}${Number(d.pnl_pct).toFixed(2)}%`;
  const sells=(d.fills||[]).filter(f=>f.side==='sell'),buys=(d.fills||[]).filter(f=>f.side==='buy');
  const sold=d.tokens==null?'—':tokenAmount(d.tokens);
  $r('rpStats').innerHTML=[['Realized P&L',hasPnl?moneySol(pnl):'—'],['Return',ret],['Tokens sold',sold],['Position fills',`${buys.length} buy · ${sells.length} sell${sells.length===1?'':'s'}`]].map(x=>`<div class="profile-stat"><span>${esc(x[0])}</span><b>${esc(x[1])}</b></div>`).join('');
  if(d.ca){$r('rpToken').href='/token/'+encodeURIComponent(d.ca);$r('rpToken').hidden=false;}
  $r('rpDisclaimer').textContent=d.disclaimer||'Recorded simulated fills and historical market movement.';
  setMoment(`${buys.length} buy${buys.length===1?'':'s'} · ${sells.length} sell${sells.length===1?'':'s'} · press Replay to watch the position unfold`,false);
  $r('rpProgressLabel').textContent='Buy to final sell';draw(d);
}
async function load(){
  if(isLoading)return;
  isLoading=true;
  const button=$r('rpPlay');button.disabled=true;button.textContent='Loading fills…';
  const slowHint=window.setTimeout(()=>setMoment('Still loading the saved fills · market candles load separately',false),4500);
  const controller=new AbortController();
  const timeout=window.setTimeout(()=>controller.abort(),15000);
  try{
    const response=await fetch('/api/replay/'+encodeURIComponent(tradeId),{cache:'no-store',signal:controller.signal});
    const data=await response.json();if(!response.ok)throw new Error(data.error||'Replay unavailable');
    render(data);if(data.market_history_pending)pollMarketHistory(0);
  }
  catch(error){
    const message=error.name==='AbortError'?'Replay data took too long to load. Tap Retry to try again.':(error.message||'Replay unavailable. Tap Retry to try again.');
    setMoment(message,true);
    $r('rpGraph').innerHTML=`<div class="replay-chart-empty"><b>Replay could not load</b><span>${esc(message)}</span></div>`;
    button.textContent='↻ Retry replay';
  }
  finally{window.clearTimeout(timeout);window.clearTimeout(slowHint);isLoading=false;button.disabled=false;}
}
async function pollMarketHistory(attempt){
  if(attempt>=8)return;
  window.setTimeout(async()=>{
    try{
      const response=await fetch('/api/replay/'+encodeURIComponent(tradeId),{cache:'no-store'});
      const data=await response.json();
      if(!response.ok)return;
      if(data.market_history){
        replayData=data;
        if(!isPlaying){draw(data);$r('rpDisclaimer').textContent=data.disclaimer||'Real pool candles with recorded simulated fills.';setMoment('Market candles loaded · replay follows the recorded fills',false);}
        else pendingMarketData=data;
        return;
      }
      if(data.market_history_pending)pollMarketHistory(attempt+1);
    }catch(_){if(attempt<3)pollMarketHistory(attempt+1);}
  },1100);
}
$r('rpPlay')?.addEventListener('click',()=>{if(replayData)playReplay();else load();});
$r('replayBack')?.addEventListener('click',event=>{let sameOrigin=false;try{sameOrigin=!!document.referrer&&new URL(document.referrer).origin===location.origin;}catch(_){}if(sameOrigin&&history.length>1){event.preventDefault();history.back();}});
window.__REPLAY_STARTED__=true;
load();
})();
