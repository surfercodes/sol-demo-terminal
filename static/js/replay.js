const replayRoot=document.getElementById('tradeReplay'), tradeId=replayRoot.dataset.trade;
const $r=id=>document.getElementById(id);
const usd=v=>v==null?'—':Number(v)>=1?'$'+Number(v).toLocaleString(undefined,{maximumFractionDigits:4}):'$'+Number(v).toPrecision(5);
const moneySol=v=>(Number(v)>=0?'+':'')+Number(v||0).toFixed(4)+' demo SOL';
let replayData=null;
function draw(d){
  const gain=Number(d.exit_price_usd)>=Number(d.entry_price_usd);const color=gain?'#71efad':'#ff8298';
  const points=gain?'M38 155 C130 145 164 132 242 118 S370 82 462 42':'M38 42 C130 52 164 68 242 88 S370 120 462 155';
  $r('rpGraph').innerHTML=`<svg viewBox="0 0 500 190" preserveAspectRatio="none"><defs><linearGradient id="rpFill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="${color}" stop-opacity=".26"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs><path d="${points} L462 178 L38 178 Z" fill="url(#rpFill)"/><path class="replay-line" d="${points}" fill="none" stroke="${color}" stroke-width="3.5" stroke-linecap="round"/><circle class="replay-start" cx="38" cy="${gain?155:42}" r="5" fill="#dce7eb"/><circle class="replay-end" cx="462" cy="${gain?42:155}" r="6" fill="${color}"/></svg><div class="replay-axis"><span>Entry recorded</span><span>Exit recorded</span></div>`;
}
function render(d){
  replayData=d;$r('rpTitle').textContent=(d.symbol||'TOKEN')+' · closed trade';$r('rpBy').textContent='By '+d.display_name+' (@'+d.username+') · '+new Date(d.ts*1000).toLocaleString();
  const pnl=Number(d.pnl_sol||0);$r('rpOutcome').textContent=moneySol(pnl);$r('rpOutcome').className=pnl>=0?'up':'dn';
  $r('rpEntry').textContent=usd(d.entry_price_usd);$r('rpExit').textContent=usd(d.exit_price_usd);
  $r('rpEntryMc').textContent=d.entry_mcap==null?'Entry MC unavailable':'$'+Number(d.entry_mcap).toLocaleString()+' MC';
  $r('rpExitMc').textContent=d.exit_mcap==null?'Exit MC unavailable':'$'+Number(d.exit_mcap).toLocaleString()+' MC';
  $r('rpStats').innerHTML=[['Realised P&L',moneySol(pnl)],['Return',`${pnl>=0?'+':''}${Number(d.pnl_pct||0).toFixed(2)}%`],['Tokens sold',Number(d.tokens).toLocaleString(undefined,{maximumFractionDigits:2})],['Exit reason',d.exit_reason||'Manual close']].map((x,i)=>`<div class="profile-stat"><span>${x[0]}</span><b>${x[1]}</b></div>`).join('');
  $r('rpDisclaimer').textContent=d.disclaimer+(d.entry_estimated?' Entry price is estimated from the stored P&L.':'');draw(d);
}
async function load(){try{const r=await fetch('/api/replay/'+tradeId);const d=await r.json();if(!r.ok)throw new Error(d.error||'Replay unavailable');render(d);}catch(e){replayRoot.innerHTML=`<div class="profile-error">${esc(e.message)}</div>`;}}
$r('rpPlay').addEventListener('click',()=>{if(!replayData)return;const g=$r('rpGraph');g.classList.remove('playing');void g.offsetWidth;g.classList.add('playing');$r('rpPlay').textContent='↻ Replay again';});
load();
