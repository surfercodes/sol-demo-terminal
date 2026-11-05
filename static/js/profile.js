const root = document.getElementById('publicProfile');
const username = root.dataset.user;
const $p = id => document.getElementById(id);
const solVal = n => window.SOL_PRICE ? (Number(n || 0).toFixed(4) + ' SOL') : (Number(n || 0).toFixed(4) + ' SOL');
const signed = n => (Number(n || 0) >= 0 ? '+' : '') + Number(n || 0).toFixed(3) + ' SOL';
function avatarHTML(url, name) { return url ? `<img src="${esc(url)}" alt="${esc(name)}">` : `<span>${esc((name || '?').slice(0,1).toUpperCase())}</span>`; }
function renderCurve(points) {
  const host = $p('prEquity');
  if (!points || points.length < 2 || points.every(x => Number(x.value) === 0)) {
    host.innerHTML = '<div class="profile-chart-empty">Closed-trade performance will appear here as this trader builds history.</div>'; return;
  }
  const values = points.map(x => Number(x.value) || 0), min = Math.min(0, ...values), max = Math.max(0, ...values);
  const range = Math.max(max - min, 0.0001), w = 760, h = 190, pad = 16;
  const pts = values.map((v, i) => [pad + i * (w - 2*pad) / Math.max(values.length - 1, 1), h-pad - ((v-min)/range)*(h-2*pad)]);
  const line = pts.map((p,i)=>(i?'L':'M')+p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' ');
  const area = line + ` L ${pts[pts.length-1][0]} ${h-pad} L ${pts[0][0]} ${h-pad} Z`;
  host.innerHTML = `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="Realised profit and loss performance chart"><defs><linearGradient id="equityFill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#67e8a2" stop-opacity=".28"/><stop offset="1" stop-color="#67e8a2" stop-opacity="0"/></linearGradient></defs><path d="${area}" fill="url(#equityFill)"/><path d="${line}" fill="none" stroke="#70efad" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="1200" stroke-dashoffset="1200" class="equity-line"/><circle cx="${pts[pts.length-1][0]}" cy="${pts[pts.length-1][1]}" r="5" fill="#a6ffd0" class="equity-dot"/></svg><div class="equity-range"><span>${esc(points[0].label)}</span><span>${esc(points[points.length-1].label)}</span></div>`;
}

function achievementSymbol(id) {
  let path = '<path d="M12 3.5l2.5 5.1 5.6.8-4 3.9.9 5.6-5-2.7-5 2.7.9-5.6-4-3.9 5.6-.8z"/>';
  if (id.startsWith('streak_')) path = '<circle cx="12" cy="12" r="7.5"/><path d="M12 2.5v3M21.5 12h-3M12 21.5v-3M2.5 12h3M12 8v4l2.8 1.8"/>';
  else if (id.startsWith('trades_') || id === 'first_trade' || id === 'first_profit' || id === 'profits_10') path = '<path d="M4 18V9m6 9V5m6 13v-7m4 7H2"/><path d="M3 7l5-3 5 4 7-5"/>';
  else if (id.startsWith('time_')) path = '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5l3.5 2"/>';
  else if (['regular','veteran','og','legend'].includes(id)) path = '<path d="M12 3l7 3v5c0 4.5-2.8 7.5-7 10-4.2-2.5-7-5.5-7-10V6z"/><path d="M8.5 12l2.2 2.2 4.8-5"/>';
  return `<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">${path}</svg>`;
}
function communitySymbol(id) {
  if (id === 'x') return '<span class="badge-letter">X</span>';
  if (id === 'tg') return '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21 4L3.8 10.7c-.9.4-.8 1.6.1 1.9l4.2 1.4 1.5 4.4c.3.9 1.5 1 1.9.2L21 4z"/><path d="M8.1 14l8-6.1-5.9 8.5"/></svg>';
  return '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="6" cy="12" r="2.4"/><circle cx="18" cy="6" r="2.4"/><circle cx="18" cy="18" r="2.4"/><path d="M8.2 11l7.6-4M8.2 13l7.6 4"/></svg>';
}
function renderMilestones(d) {
  const achievements = d.achievements || [];
  const badges = d.community_badges || [];
  $p('prAchievementCount').textContent = `${achievements.length} earned`;
  $p('prAchievements').innerHTML = achievements.length ? achievements.map((a,i)=>
    `<article class="profile-achievement-card" style="--card-index:${Math.min(i,8)}"><div class="achievement-medal">${achievementSymbol(a.id)}</div><div class="achievement-copy"><b>${esc(a.name)}</b><small>${esc(a.description || 'Milestone unlocked')}</small><span>UNLOCKED${a.unlocked_at ? ' · ' + new Date(a.unlocked_at*1000).toLocaleDateString(undefined,{month:'short',year:'numeric'}) : ''}</span></div></article>`
  ).join('') : '<div class="profile-chart-empty">No achievements unlocked yet. Keep building your activity history.</div>';
  $p('prBadgeCount').textContent = `${badges.length} earned`;
  $p('prBadges').innerHTML = badges.length ? badges.map(b=>
    `<div class="profile-community-badge"><div class="community-badge-mark">${communitySymbol(b.id)}</div><div><b>${esc(b.name)}</b><small>COMMUNITY BADGE</small></div><span class="badge-check" aria-label="Earned">✓</span></div>`
  ).join('') : '<div class="profile-chart-empty">No community badges yet.</div>';
}

function render(d) {
  document.title = `${d.display_name} (@${d.username}) · SOL Demo`;
  $p('publicProfile').classList.add(d.profile_theme || 'theme_slate');
  $p('prAvatar').innerHTML = avatarHTML(d.avatar, d.display_name);
  $p('prName').textContent = d.display_name;
  $p('prHandle').textContent = '@' + d.username;
  $p('prBio').textContent = d.bio || 'No bio yet.';
  $p('prOnline').textContent = d.online ? '● Online now' : '● Offline';
  $p('prOnline').classList.toggle('is-online', !!d.online);
  const joined = new Date(d.joined*1000).toLocaleDateString(undefined,{month:'short',year:'numeric'});
  $p('prJoined').textContent = 'Joined ' + joined;
  $p('prActiveTime').textContent = (Number(d.active_seconds || 0) / 3600).toFixed(1) + 'h';
  $p('prStreak').textContent = Number(d.streak_days || 0).toLocaleString();
  renderMilestones(d);
  $p('prRoi').textContent = signed(d.net_sol);
  $p('prRoi').className = Number(d.net_sol) >= 0 ? 'up' : 'dn';
  const stats = [
    ['Portfolio value', solVal(d.total_sol), 'Cash + open positions'],
    ['Realised P&L', signed(d.net_sol), `${Number(d.roi_pct)>=0?'+':''}${Number(d.roi_pct).toFixed(1)}% total return`],
    ['Unrealised P&L', signed(d.unrealized_sol), 'Open positions'],
    ['Win rate', d.win_rate == null ? '—' : Number(d.win_rate).toFixed(1)+'%', `${d.wins} wins · ${d.losses} losses`]
  ];
  $p('prStats').innerHTML = stats.map((x,i)=>`<div class="profile-stat" style="--delay:${i*65}ms"><span>${x[0]}</span><b class="${i===1||i===2 ? (Number(i===1?d.net_sol:d.unrealized_sol)>=0?'up':'dn') : ''}">${x[1]}</b><small>${x[2]}</small></div>`).join('');
  renderCurve(d.equity_curve);
  const positions = d.positions || [];
  $p('prPosCount').textContent = positions.length + (positions.length===1?' position':' positions');
  $p('prPositions').innerHTML = positions.length ? positions.map(p=>`<a class="profile-position" href="/token/${encodeURIComponent(p.ca)}"><span class="profile-token-avatar">${p.image?`<img src="${esc(p.image)}" alt="">`:esc((p.symbol||'?').slice(0,1))}</span><span class="profile-token-name"><b>${esc(p.symbol||'TOKEN')}</b><small>${esc(p.name||'Solana token')}</small></span><span class="profile-token-value"><b>${solVal(p.value_sol)}</b><small class="${Number(p.pnl_sol)>=0?'up':'dn'}">${signed(p.pnl_sol)} · ${Number(p.pnl_pct||0).toFixed(1)}%</small></span></a>`).join('') : '<div class="profile-chart-empty">No open positions right now.</div>';
  const trades = d.recent_trades || [];
  $p('prTrades').innerHTML = trades.length ? trades.map(t=>`<div class="profile-trade"><span class="profile-trade-icon">${esc((t.symbol||'?').slice(0,1))}</span><span class="profile-trade-name"><b>${esc(t.symbol||'TOKEN')}</b><small>${new Date(t.ts*1000).toLocaleString()}</small></span><span class="profile-trade-pnl ${Number(t.pnl_sol)>=0?'up':'dn'}"><b>${signed(t.pnl_sol)}</b><small>${Number(t.pnl_pct||0)>=0?'+':''}${Number(t.pnl_pct||0).toFixed(1)}%</small></span><a class="mini" href="/replay/${t.id}">Replay ↗</a></div>`).join('') : '<div class="profile-chart-empty">No closed trades to replay yet.</div>';
  if (window.ME && window.ME.username.toLowerCase()===d.username.toLowerCase()) $p('prEdit').hidden=false;
}
async function load() {
  try { const r=await fetch('/api/trader/'+encodeURIComponent(username),{cache:'no-store'}); const d=await r.json(); if(!r.ok)throw new Error(d.error||'Profile not found'); render(d); }
  catch(e){root.innerHTML=`<div class="profile-error">${esc(e.message||'Could not load profile')}</div>`;}
}
$p('prShare').addEventListener('click', async()=>{
  const url=location.href;
  try { if(navigator.share) await navigator.share({title:'SOL Demo trader profile',url}); else {await navigator.clipboard.writeText(url);toast('Profile link copied');} }
  catch(e) { try { await navigator.clipboard.writeText(url); toast('Profile link copied'); } catch(_) { toast('Could not share this profile'); } }
});
document.addEventListener('me',load);
document.addEventListener('solprice',()=>{});
load();
setInterval(load,30000);
