const root = document.getElementById('publicProfile');
let achievementVisibleCount=6, communityBadgeVisibleCount=6, currentProfileData=null;
const username = root.dataset.user;
const $p = id => document.getElementById(id);
const solVal = n => window.SOL_PRICE ? (Number(n || 0).toFixed(4) + ' SOL') : (Number(n || 0).toFixed(4) + ' SOL');
const signed = n => (Number(n || 0) >= 0 ? '+' : '') + Number(n || 0).toFixed(3) + ' SOL';
function avatarHTML(url, name) { return url ? `<img src="${esc(url)}" alt="${esc(name)}" loading="lazy" decoding="async">` : `<span>${esc((name || '?').slice(0,1).toUpperCase())}</span>`; }
const themeRanks={theme_slate:'RANK I · STARTER',theme_ocean:'RANK II · RISING',theme_ember:'RANK III · PRO',theme_gold:'RANK IV · ELITE',theme_legend:'RANK V · LEGEND',theme_sunset:'BONUS · AFTERGLOW',theme_cyber:'BONUS · CYBERWAVE',theme_mint:'BONUS · MINT CIRCUIT',theme_violet:'BONUS · ULTRAVIOLET',theme_kryptoing:'EXCLUSIVE · KRYPTOING PRESTIGE',theme_atlas:'PREMIUM · ATLAS BLUE'};
const badgeGlyphs={new_arrival:'✦',regular:'◈',veteran:'✧',og:'♛',legend:'♛',streak_3:'↗',streak_7:'⌁',streak_14:'✧',streak_30:'♨',streak_100:'♛',first_trade:'⇄',trades_10:'↗',trades_100:'✳',first_profit:'↗',profits_10:'✦',time_1h:'◷',time_5h:'◷',time_25h:'◷',time_50h:'◷',exit_liquidity_champ:'☠',red_candle_survivor:'🕯',market_scout:'⌕',community_regular:'✺'};
function badgeTier(id){return /legend|og|_100|_50h|_30|_25h|profits_10/.test(id||'')?'legend':/veteran|trades_10|streak_14|time_5h|first_profit/.test(id||'')?'pro':'starter';}
function badgeType(id){return (id||'').startsWith('streak_')?'STREAK':(id||'').includes('trade')||(id||'').includes('profit')?'TRADING':(id||'').startsWith('time_')?'PRESENCE':'MILESTONE';}
function streakTier(days){return days>=100?'legend':days>=30?'month':days>=14?'fortnight':days>=7?'week':days>=3?'steady':days>=1?'starting':'zero';}
function renderCurve(points) {
  const host = $p('prEquity');
  if (!points || points.length < 2 || points.every(x => Number(x.value) === 0)) {
    host.innerHTML = '<svg class="profile-empty-chart" viewBox="0 0 760 190" preserveAspectRatio="none" aria-hidden="true"><path d="M0 34H760M0 82H760M0 130H760M0 178H760"/><path class="empty-baseline" d="M0 154H760"/></svg><div class="profile-chart-empty"><b>Performance chart ready</b><span>Closed trades will draw your realised history here.</span></div>'; return;
  }
  const values = points.map(x => Number(x.value) || 0), min = Math.min(0, ...values), max = Math.max(0, ...values);
  const range = Math.max(max - min, 0.0001), w = 760, h = 190, pad = 16;
  const pts = values.map((v, i) => [pad + i * (w - 2*pad) / Math.max(values.length - 1, 1), h-pad - ((v-min)/range)*(h-2*pad)]);
  const line = pts.map((p,i)=>(i?'L':'M')+p[0].toFixed(1)+' '+p[1].toFixed(1)).join(' ');
  const area = line + ` L ${pts[pts.length-1][0]} ${h-pad} L ${pts[0][0]} ${h-pad} Z`;
  host.innerHTML = `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="Realised profit and loss performance chart"><defs><linearGradient id="equityFill" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#67e8a2" stop-opacity=".28"/><stop offset="1" stop-color="#67e8a2" stop-opacity="0"/></linearGradient></defs><path d="${area}" fill="url(#equityFill)"/><path d="${line}" fill="none" stroke="#70efad" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" stroke-dasharray="1200" stroke-dashoffset="1200" class="equity-line"/><circle cx="${pts[pts.length-1][0]}" cy="${pts[pts.length-1][1]}" r="5" fill="#a6ffd0" class="equity-dot"/></svg><div class="equity-range"><span>${esc(points[0].label)}</span><span>${esc(points[points.length-1].label)}</span></div>`;
}
function render(d) {
  currentProfileData=d;
  document.title = `${d.display_name} (@${d.username}) · SOL Demo`;
  $p('publicProfile').classList.remove('theme_slate','theme_ocean','theme_ember','theme_gold','theme_legend','theme_sunset','theme_cyber','theme_mint','theme_violet','theme_kryptoing','theme_atlas');
  const themeIds=['theme_slate','theme_ocean','theme_ember','theme_gold','theme_legend','theme_sunset','theme_cyber','theme_mint','theme_violet','theme_kryptoing','theme_atlas'];
  $p('publicProfile').classList.add(themeIds.includes(d.profile_theme)?d.profile_theme:'theme_slate');
  $p('prThemeRank').textContent=themeRanks[d.profile_theme]||themeRanks.theme_slate;
  $p('prAvatar').innerHTML = avatarHTML(d.avatar, d.display_name);
  $p('prAvatar').classList.toggle('is-online', !!d.online);
  $p('prName').textContent = d.display_name;
  $p('prHandle').textContent = '@' + d.username;
  $p('prBio').textContent = d.bio || 'No bio yet.';
  const seen = Number(d.last_seen || 0);
  const ago = seen ? Math.max(0, Math.floor(Date.now()/1000-seen)) : null;
  const lastSeenText = ago == null ? 'No recent activity' : ago < 60 ? 'Seen just now' : ago < 3600 ? `Seen ${Math.floor(ago/60)}m ago` : ago < 86400 ? `Seen ${Math.floor(ago/3600)}h ago` : `Seen ${Math.floor(ago/86400)}d ago`;
  $p('prOnline').textContent = d.online ? '● Online now' : '● Offline · ' + lastSeenText;
  $p('prOnline').classList.toggle('is-online', !!d.online);
  const joined = new Date(d.joined*1000).toLocaleDateString(undefined,{month:'short',year:'numeric'});
  $p('prJoined').textContent = 'Joined ' + joined;
  $p('prRoi').textContent = signed(d.net_sol);
  $p('prRoi').className = Number(d.net_sol) >= 0 ? 'up' : 'dn';
  const valuationNote=$p('prValuationNote');
  if(valuationNote){valuationNote.hidden=d.valuation_complete!==false;valuationNote.textContent=`${Number(d.unpriced_positions||0)} open position${Number(d.unpriced_positions||0)===1?' is':'s are'} excluded from current valuation because a fresh quote is unavailable.`;}
  const stats = [
    ['Portfolio value', solVal(d.total_sol), 'Cash + open positions'],
    ['Realised P&L', signed(d.net_sol), `${Number(d.roi_pct)>=0?'+':''}${Number(d.roi_pct).toFixed(1)}% total return`],
    ['Unrealised P&L', signed(d.unrealized_sol), 'Open positions'],
    ['Win rate', d.win_rate == null ? '—' : Number(d.win_rate).toFixed(1)+'%', `${d.wins} wins · ${d.losses} losses`],
    ['Current streak', `${Number(d.streak_days||0)} days`, 'Consecutive active UTC days'],
    ['Active time', `${(Number(d.active_seconds||0)/3600).toFixed(1)}h`, 'Time spent with the app visible']
  ];
  const statIcons=['◒','↗','◌','◎','♨','◷'];
  $p('prStats').innerHTML = stats.map((x,i)=>`<div class="profile-stat" style="--delay:${i*65}ms"><div class="profile-stat-head"><span>${x[0]}</span><i aria-hidden="true">${statIcons[i]}</i></div><b class="${i===1||i===2 ? (Number(i===1?d.net_sol:d.unrealized_sol)>=0?'up':'dn') : ''}">${x[1]}</b><small>${x[2]}</small></div>`).join('');
  renderCurve(d.equity_curve);
  const achievements=d.achievements||[];
  const badges=d.community_badges||[];
  const totalCollected=achievements.length+badges.length;
  $p('prAchievementCount').textContent=`${achievements.length} achievements · ${badges.length} badges`;
  $p('prCollector').innerHTML=`<i></i>${totalCollected} collected`;
  const featured=[...achievements.slice(-3).map(a=>({name:a.name,glyph:badgeGlyphs[a.id]||'✦',tier:badgeTier(a.id)})),...badges.slice(0,2).map(b=>({name:b.name,glyph:/share/i.test(b.name)?'↗':'✧',tier:'community'}))].slice(0,4);
  $p('prFeaturedBadges').innerHTML=featured.length?featured.map(b=>`<span class="profile-badge-mini" data-tier="${b.tier}" title="${esc(b.name)}" aria-label="${esc(b.name)}"><i aria-hidden="true">${b.glyph}</i></span>`).join(''):'<span class="profile-badge-empty">Badges appear here</span>';
  const streak=Math.max(0,Math.floor(Number(d.streak_days)||0));
  $p('prStreak').dataset.tier=streakTier(streak);
  $p('prStreak').setAttribute('aria-label',`${streak} ${streak===1?'day':'days'} of activity in a row`);
  $p('prStreakDays').textContent=streak;
  const achievementCards=achievements.map(a=>`<button class="achievement-card" type="button" data-achievement="${esc(a.id)}" data-name="${esc(a.name)}" data-description="${esc(a.description||'A milestone in the demo terminal.')}" data-theme="${esc(a.theme||'')}" data-tier="${badgeTier(a.id)}"><span class="ach-medal" aria-hidden="true"><span class="ach-icon">${badgeGlyphs[a.id]||'✦'}</span></span><span class="ach-copy"><small class="ach-type">${badgeType(a.id)}</small><b>${esc(a.name)}</b><small>Earned ${new Date(a.unlocked_at*1000).toLocaleDateString(undefined,{month:'short',day:'numeric',year:'numeric'})} · Tap for details</small></span><span class="ach-check" aria-label="Unlocked">✓</span></button>`);
  $p('prAchievements').innerHTML=achievementCards.length?achievementCards.slice(0,achievementVisibleCount).join(''):'<div class="profile-chart-empty">Your first achievement is waiting. Keep exploring the demo terminal to start your collection.</div>';
  const toggle=$p('prAchievementsToggle');
  toggle.hidden=achievementCards.length<=6;
  toggle.textContent=achievementVisibleCount>=achievementCards.length?'Show fewer achievements':`Show ${Math.min(6,achievementCards.length-achievementVisibleCount)} more · ${achievementCards.length-achievementVisibleCount} remaining`;
  $p('prCommunityBadges').innerHTML=badges.slice(0,communityBadgeVisibleCount).map(b=>`<span class="community-badge">✦ ${esc(b.name)}</span>`).join('');
  const communityToggle=$p('prCommunityBadgesToggle');
  communityToggle.hidden=badges.length<=6;
  communityToggle.textContent=communityBadgeVisibleCount>=badges.length?'Show fewer badges':`Show ${Math.min(6,badges.length-communityBadgeVisibleCount)} more · ${badges.length-communityBadgeVisibleCount} remaining`;
  const positions = d.positions || [];
  $p('prPosCount').textContent = positions.length + (positions.length===1?' position':' positions');
  $p('prPositions').innerHTML = positions.length ? positions.map(p=>`<a class="profile-position" href="/token/${encodeURIComponent(p.ca)}"><span class="profile-token-avatar">${p.image?`<img src="${esc(p.image)}" alt="" loading="lazy" decoding="async">`:esc((p.symbol||'?').slice(0,1))}</span><span class="profile-token-name"><b>${esc(p.symbol||'TOKEN')}</b><small>${esc(p.name||'Solana token')}</small></span><span class="profile-token-value"><b>${p.value_sol==null?'—':solVal(p.value_sol)}</b><small class="${p.pnl_sol==null?'mut':Number(p.pnl_sol)>=0?'up':'dn'}">${p.pnl_sol==null?'Current quote unavailable':`${signed(p.pnl_sol)} · ${Number(p.pnl_pct||0).toFixed(1)}%`}</small></span></a>`).join('') : '<div class="profile-chart-empty">No open positions right now.</div>';
  const trades = d.recent_trades || [];
  $p('prTrades').innerHTML = trades.length ? trades.map(t=>`<div class="profile-trade"><span class="profile-trade-icon">${esc((t.symbol||'?').slice(0,1))}</span><span class="profile-trade-name"><b>${esc(t.symbol||'TOKEN')}</b><small>${new Date(t.ts*1000).toLocaleString()}</small></span><span class="profile-trade-pnl ${Number(t.pnl_sol)>=0?'up':'dn'}"><b>${signed(t.pnl_sol)}</b><small>${Number(t.pnl_pct||0)>=0?'+':''}${Number(t.pnl_pct||0).toFixed(1)}%</small></span><a class="mini" href="/replay/${t.id}">Replay ↗</a></div>`).join('') : '<div class="profile-chart-empty">No closed trades to replay yet.</div>';
  const ownProfile = !!(window.ME && window.ME.username.toLowerCase()===d.username.toLowerCase());
  $p('prEdit').hidden = !ownProfile;
  $p('prTip').hidden = !window.ME || ownProfile;
  $p('prTip').dataset.tipUser = d.username;
}
$p('prAchievements').addEventListener('click',e=>{
  const card=e.target.closest('[data-achievement]'); if(!card)return;
  window.showAchievementInfo({name:card.dataset.name,description:card.dataset.description,theme:card.dataset.theme,glyph:badgeGlyphs[card.dataset.achievement]||'✦'},false);
});
$p('prCommunityBadgesToggle').addEventListener('click',()=>{
  if(!currentProfileData)return;
  const count=(currentProfileData.community_badges||[]).length;
  communityBadgeVisibleCount=communityBadgeVisibleCount>=count?6:Math.min(count,communityBadgeVisibleCount+6);
  render(currentProfileData);
});
$p('prAchievementsToggle').addEventListener('click',()=>{
  if(!currentProfileData)return;
  const count=(currentProfileData.achievements||[]).length;
  achievementVisibleCount=achievementVisibleCount>=count?6:Math.min(count,achievementVisibleCount+6);
  render(currentProfileData);
});
let profileLoading=false;
async function load() {
  if(profileLoading)return;
  profileLoading=true;
  try {
    const r=await fetch('/api/trader/'+encodeURIComponent(username),{cache:'no-store'});
    const d=await r.json();
    if(!r.ok)throw new Error(d.error||'Profile not found');
    $p('prError').hidden=true;
    render(d);
    if(d.valuation_pending&&document.visibilityState==='visible')setTimeout(load,2200);
  }
  catch(e){$p('prError').textContent=e.message||'Could not load profile';$p('prError').hidden=false;}
  finally{profileLoading=false;}
}
$p('prTip').addEventListener('click',()=>{if($p('prTip').dataset.tipUser&&window.openTipModal)window.openTipModal($p('prTip').dataset.tipUser);});
$p('prShare').addEventListener('click', async()=>{
  const url=location.href;
  try { if(navigator.share) await navigator.share({title:'SOL Demo trader profile',url}); else {await navigator.clipboard.writeText(url);toast('Profile link copied');} }
  catch(e) { try { await navigator.clipboard.writeText(url); toast('Profile link copied'); } catch(_) { toast('Could not share this profile'); } }
});
document.addEventListener('me',load);
document.addEventListener('solprice',()=>{});
load();
setInterval(load,30000);
