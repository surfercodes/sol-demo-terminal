const replayRoot=document.getElementById('tradeReplay'), tradeId=replayRoot.dataset.trade;
const $r=id=>document.getElementById(id);
const usd=v=>v==null?'—':Number(v)>=1?'$'+Number(v).toLocaleString(undefined,{maximumFractionDigits:4}):'$'+Number(v).toPrecision(5);
const moneySol=v=>(Number(v)>=0?'+':'')+Number(v||0).toFixed(4)+' demo SOL';
let replayData=null;
function draw(d){
  const entry=Number(d.entry_price_usd),exit=Number(d.exit_price_usd);
  const valid=Number.isFinite(entry)&&entry>0&&Number.isFinite(exit)&&exit>0;
  const gain=d.pnl_sol!=null?Number(d.pnl_sol)>=0:valid?exit>=entry:null;
  const color=gain==null?'#93a0a9':gain?'#8ce8b4':'#ff8296';
  const startY=94,endY=94;
  const path=`M 48 ${startY} L 452 ${endY}`;
  $r('rpGraph').innerHTML=`<svg viewBox="0 0 500 190" preserveAspectRatio="none" role="img" aria-label="Timeline of the recorded entry and exit fills"><g class="replay-grid"><path d="M48 38 H452 M48 94 H452 M48 150 H452"/></g><path class="replay-guide" d="M48 ${startY} H452"/><path class="replay-line" d="${path}" fill="none" stroke="${color}" stroke-width="3" stroke-linecap="round"/><circle class="replay-start" cx="48" cy="${startY}" r="5"/><circle class="replay-end" cx="452" cy="${endY}" r="6"/><text class="replay-label" x="48" y="${startY-14}" text-anchor="start">ENTRY FILL</text><text class="replay-label" x="452" y="${endY-14}" text-anchor="end">EXIT FILL</text></svg><div class="replay-axis"><span>Entry recorded</span><small>${valid?'Two recorded fills · no price path inferred':'Price comparison unavailable'}</small><span>Exit recorded</span></div>`;
}
function render(d){
  replayData=d;$r('rpTitle').textContent=(d.symbol||'TOKEN')+' · closed trade';$r('rpBy').textContent='By '+d.display_name+' (@'+d.username+') · '+new Date(d.ts*1000).toLocaleString();
  const hasPnl=d.pnl_sol!=null,pnl=Number(d.pnl_sol||0);$r('rpOutcome').textContent=hasPnl?moneySol(pnl):'P&L unavailable';$r('rpOutcome').className=hasPnl?(pnl>=0?'up':'dn'):'';
  $r('rpEntry').textContent=usd(d.entry_price_usd);$r('rpExit').textContent=usd(d.exit_price_usd);
  $r('rpEntryMc').textContent=d.entry_mcap==null?'Entry MC unavailable':'$'+Number(d.entry_mcap).toLocaleString()+' MC';
  $r('rpExitMc').textContent=d.exit_mcap==null?'Exit MC unavailable':'$'+Number(d.exit_mcap).toLocaleString()+' MC';
  const ret=d.pnl_pct==null?'—':`${Number(d.pnl_pct)>=0?'+':''}${Number(d.pnl_pct).toFixed(2)}%`;
  const sold=d.tokens==null?'—':Number(d.tokens).toLocaleString(undefined,{maximumFractionDigits:2});
  $r('rpStats').innerHTML=[['Realised P&L',hasPnl?moneySol(pnl):'—'],['Return',ret],['Tokens sold',sold],['Exit reason',d.exit_reason||'Manual close']].map(x=>`<div class="profile-stat"><span>${x[0]}</span><b>${esc(x[1])}</b></div>`).join('');
  if(d.ca){$r('rpToken').href='/token/'+encodeURIComponent(d.ca);$r('rpToken').hidden=false;}
  $r('rpDisclaimer').textContent=d.disclaimer+(d.entry_estimated?' Entry price is estimated from the stored P&L.':'');draw(d);
}
async function load(){try{const r=await fetch('/api/replay/'+tradeId);const d=await r.json();if(!r.ok)throw new Error(d.error||'Replay unavailable');render(d);}catch(e){replayRoot.innerHTML=`<div class="profile-error">${esc(e.message)}</div>`;}}
$r('rpPlay').addEventListener('click',()=>{if(!replayData)return;const g=$r('rpGraph');g.classList.remove('playing');void g.offsetWidth;g.classList.add('playing');$r('rpPlay').textContent='↻ Replay fills';});
$r('replayBack').addEventListener('click',e=>{let sameOrigin=false;try{sameOrigin=!!document.referrer&&new URL(document.referrer).origin===location.origin;}catch(_){}if(sameOrigin&&history.length>1){e.preventDefault();history.back();}});
load();
