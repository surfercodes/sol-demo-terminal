const replayRoot=document.getElementById('tradeReplay'), tradeId=replayRoot.dataset.trade;
const $r=id=>document.getElementById(id);
const usd=v=>v==null?'—':Number(v)>=1?'$'+Number(v).toLocaleString(undefined,{maximumFractionDigits:4}):'$'+Number(v).toPrecision(5);
const moneySol=v=>(Number(v)>=0?'+':'')+Number(v||0).toFixed(4)+' demo SOL';
const chartPrice=v=>v>=1000?'$'+v.toLocaleString(undefined,{maximumFractionDigits:0}):v>=1?'$'+v.toLocaleString(undefined,{maximumFractionDigits:2}):'$'+v.toPrecision(3);
let replayData=null;

function draw(d){
  const entry=Number(d.entry_price_usd), exit=Number(d.exit_price_usd);
  const valid=Number.isFinite(entry)&&entry>0&&Number.isFinite(exit)&&exit>0;
  const gain=valid?exit>=entry:d.pnl_sol!=null?Number(d.pnl_sol)>=0:null;
  const color=gain==null?'#93a0a9':gain?'#8ce8b4':'#ff8296';
  const grid='<g class="replay-grid"><path d="M58 36 H452 M58 72 H452 M58 108 H452 M58 144 H452"/></g>';
  if(!valid){
    $r('rpGraph').innerHTML=`<svg viewBox="0 0 500 190" preserveAspectRatio="none" role="img" aria-label="Recorded trade price chart unavailable">${grid}<text class="replay-empty-label" x="255" y="91" text-anchor="middle">RECORDED PRICES UNAVAILABLE</text><text class="replay-empty-sub" x="255" y="108" text-anchor="middle">The trade summary is still available below.</text></svg><div class="replay-axis"><span>Entry</span><small>No price series was stored for this fill</small><span>Exit</span></div>`;
    return;
  }
  const low=Math.min(entry,exit), high=Math.max(entry,exit);
  const pad=(high-low)*.18 || high*.08;
  const min=Math.max(Number.MIN_VALUE,low-pad), max=high+pad;
  const x1=72,x2=442,top=28,bottom=151;
  const yOf=v=>bottom-((v-min)/(max-min))*(bottom-top);
  const y1=yOf(entry),y2=yOf(exit);
  const line=`M ${x1} ${y1.toFixed(2)} L ${x2} ${y2.toFixed(2)}`;
  const area=`${line} L ${x2} ${bottom} L ${x1} ${bottom} Z`;
  const ticks=[0,1,2,3].map(i=>{const y=36+i*36,p=max-(max-min)*(i/3);return `<text class="replay-y-label" x="7" y="${y+3}">${esc(chartPrice(p))}</text>`;}).join('');
  const startLabelY=y1<48?y1+19:y1-11, endLabelY=y2<48?y2+19:y2-11;
  $r('rpGraph').innerHTML=`<svg viewBox="0 0 500 190" preserveAspectRatio="none" role="img" aria-label="Price comparison chart from the recorded entry fill to the recorded exit fill"><defs><linearGradient id="replayArea" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".24"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>${grid}${ticks}<path class="replay-area" d="${area}" fill="url(#replayArea)"/><path class="replay-line" d="${line}" fill="none" stroke="${color}" pathLength="460" stroke-width="3" stroke-linecap="round"/><circle class="replay-start" cx="${x1}" cy="${y1}" r="5"/><circle class="replay-end" cx="${x2}" cy="${y2}" r="6"/><text class="replay-label" x="${x1+6}" y="${startLabelY}" text-anchor="start">${esc(chartPrice(entry))}</text><text class="replay-label" x="${x2-5}" y="${endLabelY}" text-anchor="end">${esc(chartPrice(exit))}</text></svg><div class="replay-axis"><span>Entry fill</span><small>Recorded endpoints · no tick history</small><span>Exit fill</span></div>`;
}

function render(d){
  replayData=d;
  $r('rpTitle').textContent=(d.symbol||'TOKEN')+' · closed trade';
  $r('rpBy').textContent='By '+d.display_name+' (@'+d.username+') · '+new Date(d.ts*1000).toLocaleString();
  const hasPnl=d.pnl_sol!=null,pnl=Number(d.pnl_sol||0);
  $r('rpOutcome').textContent=hasPnl?moneySol(pnl):'P&L unavailable';
  $r('rpOutcome').className=hasPnl?(pnl>=0?'up':'dn'):'';
  $r('rpEntry').textContent=usd(d.entry_price_usd);$r('rpExit').textContent=usd(d.exit_price_usd);
  $r('rpEntryMc').textContent=d.entry_mcap==null?'Entry MC unavailable':'$'+Number(d.entry_mcap).toLocaleString()+' MC';
  $r('rpExitMc').textContent=d.exit_mcap==null?'Exit MC unavailable':'$'+Number(d.exit_mcap).toLocaleString()+' MC';
  const ret=d.pnl_pct==null?'—':`${Number(d.pnl_pct)>=0?'+':''}${Number(d.pnl_pct).toFixed(2)}%`;
  const sold=d.tokens==null?'—':Number(d.tokens).toLocaleString(undefined,{maximumFractionDigits:2});
  $r('rpStats').innerHTML=[['Realised P&L',hasPnl?moneySol(pnl):'—'],['Return',ret],['Tokens sold',sold],['Exit reason',d.exit_reason||'Manual close']].map(x=>`<div class="profile-stat"><span>${x[0]}</span><b>${esc(x[1])}</b></div>`).join('');
  if(d.ca){$r('rpToken').href='/token/'+encodeURIComponent(d.ca);$r('rpToken').hidden=false;}
  $r('rpDisclaimer').textContent=(d.disclaimer||'Recorded simulated fills; the chart compares stored entry and exit prices.')+(d.entry_estimated?' Entry price is estimated from the stored P&L.':'');
  draw(d);
}
async function load(){try{const r=await fetch('/api/replay/'+tradeId);const d=await r.json();if(!r.ok)throw new Error(d.error||'Replay unavailable');render(d);}catch(e){replayRoot.innerHTML=`<div class="profile-error">${esc(e.message)}</div>`;}}
$r('rpPlay').addEventListener('click',()=>{if(!replayData)return;const g=$r('rpGraph');g.classList.remove('playing');void g.offsetWidth;g.classList.add('playing');$r('rpPlay').textContent='↻ Replay chart';});
$r('replayBack').addEventListener('click',e=>{let sameOrigin=false;try{sameOrigin=!!document.referrer&&new URL(document.referrer).origin===location.origin;}catch(_){}if(sameOrigin&&history.length>1){e.preventDefault();history.back();}});
load();
