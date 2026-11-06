const $e = id => document.getElementById(id);
let avatarData = null, profileLoaded = false;
const THEME_META=[
  {id:'theme_slate',name:'Slate',rank:'RANK I · STARTER',unlock:'New Arrival · unlocked at signup',accent:'#a9b6c8'},
  {id:'theme_ocean',name:'Tidal',rank:'RANK II · RISING',unlock:'Earn Regular, One Week Strong or Getting Active',accent:'#52d5e6'},
  {id:'theme_ember',name:'Ember',rank:'RANK III · PRO',unlock:'Earn Veteran or Monthly Regular',accent:'#ff9a68'},
  {id:'theme_gold',name:'Aurum',rank:'RANK IV · ELITE',unlock:'Earn OG, Century or Dedicated',accent:'#f2ce70'},
  {id:'theme_legend',name:'Nebula',rank:'RANK V · LEGEND',unlock:'Earn Legend, Consistent Closer or Terminal Veteran',accent:'#bd91ff'},
  {id:'theme_sunset',name:'Afterglow',rank:'BONUS · EXIT LIQUIDITY',unlock:'Earn Exit Liquidity Champ',accent:'#ff6e91'},
  {id:'theme_cyber',name:'Cyberwave',rank:'BONUS · RED CANDLE',unlock:'Earn Red Candle Survivor',accent:'#a78bfa'},
  {id:'theme_mint',name:'Mint Circuit',rank:'BONUS · EXPLORER',unlock:'Earn Market Scout',accent:'#64e8b4'},
  {id:'theme_violet',name:'Ultraviolet',rank:'BONUS · COMMUNITY',unlock:'Earn Community Regular',accent:'#d18cff'},
  {id:'theme_kryptoing',name:'Kryptoing Prestige',rank:'EXCLUSIVE · COMMUNITY QUEST',unlock:'Complete all 3 Support the builder tasks · About → Support the builder',accent:'#f4c76b',href:'/about#community-tasks'},
  {id:'theme_atlas',name:'Atlas Blue',rank:'PREMIUM · ATLAS PARTNER QUEST',unlock:'Join Atlas Discord · About → Ads & partner quests',accent:'#2878ff',href:'/about#ads-task'}
];
const onboarding=$e('profileEditor')?.dataset.onboarding==='1';
let selectedTheme='theme_slate';
function paintAvatar(name) { $e('editAvatar').innerHTML = avatarData ? `<img src="${esc(avatarData)}" alt="Profile picture">` : `<span>${esc((name||'?').slice(0,1).toUpperCase())}</span>`; }
function updateCount(){ $e('bioCount').textContent=String($e('profileBio').value.length); }
function paintThemes(available){
  const select=$e('profileTheme'),grid=$e('profileThemeGrid');
  const unlocked=new Set(available||['theme_slate']);
  const allowed=THEME_META.filter(t=>unlocked.has(t.id));
  select.innerHTML=allowed.map(t=>`<option value="${t.id}">${t.name}</option>`).join('');
  if(!unlocked.has(selectedTheme))selectedTheme='theme_slate';
  select.value=selectedTheme;
  grid.innerHTML=THEME_META.map(t=>{const open=unlocked.has(t.id),active=t.id===selectedTheme;return `<button class="profile-theme-option${active?' selected':''}${open?'':' locked'}" type="button" data-theme="${t.id}" data-href="${t.href||'/about#community-tasks'}" data-unlocked="${open?1:0}" aria-pressed="${active}" aria-label="${open?'Select':'View unlock task for'} ${t.name}" style="--theme-swatch:${t.accent}"><span class="theme-option-art ${t.id}"><i></i><i></i><i></i></span><span class="theme-option-copy"><small>${t.rank}</small><b>${t.name}</b><span>${open?'Unlocked · '+t.unlock.split('·')[0].trim():'Locked · Click to see how to unlock'}</span></span><span class="theme-option-state">${open?(active?'✓':'＋'):'🔒'}</span></button>`;}).join('');
}
async function loadProfile(){
  if(!window.ME){$e('profileSaveState').textContent='Log in to edit your profile.';$e('saveProfile').disabled=true;return;}
  try{const r=await fetch('/api/profile/me');if(!r.ok)throw new Error('Could not load profile');const d=await r.json();$e('displayName').value=d.display_name||d.username;$e('profileBio').value=d.bio||'';avatarData=d.avatar||null;
    selectedTheme=d.profile_theme||'theme_slate';paintThemes(d.available_themes);paintAvatar(d.display_name||d.username);updateCount();profileLoaded=true;
    const profileLink=$e('signupViewProfile');if(profileLink)profileLink.href='/profile/'+encodeURIComponent(d.username);}
  catch(e){toast(e.message);}
}
async function fileToAvatar(file){
  if(!file || !/^image\/(png|jpeg|webp)$/.test(file.type)){toast('Choose a PNG, JPG or WebP image');return;}
  const img=new Image(), url=URL.createObjectURL(file);
  img.onload=()=>{const canvas=document.createElement('canvas');canvas.width=160;canvas.height=160;const ctx=canvas.getContext('2d');const side=Math.min(img.width,img.height);const sx=(img.width-side)/2,sy=(img.height-side)/2;ctx.drawImage(img,sx,sy,side,side,0,0,160,160);canvas.toBlob(blob=>{URL.revokeObjectURL(url);if(!blob){toast('Could not process image');return;}if(blob.size>50000){toast('Image is still too large. Choose a smaller image.');return;}const reader=new FileReader();reader.onload=()=>{avatarData=reader.result;paintAvatar($e('displayName').value||window.ME.username);};reader.readAsDataURL(blob);},'image/webp',.76);};
  img.onerror=()=>{URL.revokeObjectURL(url);toast('Could not open that image');};img.src=url;
}
$e('avatarFile').addEventListener('change',e=>fileToAvatar(e.target.files[0]));
$e('profileThemeGrid').addEventListener('click',e=>{const b=e.target.closest('.profile-theme-option[data-theme]');if(!b)return;if(b.dataset.unlocked!=='1'){location.href=b.dataset.href||'/about#community-tasks';return;}selectedTheme=b.dataset.theme;$e('profileTheme').value=selectedTheme;$e('profileThemeGrid').querySelectorAll('.profile-theme-option').forEach(x=>{const active=x===b;x.classList.toggle('selected',active);x.setAttribute('aria-pressed',String(active));x.querySelector('.theme-option-state').textContent=active?'✓':x.dataset.unlocked==='1'?'＋':'🔒';});});
$e('removeAvatar').addEventListener('click',()=>{avatarData='';paintAvatar($e('displayName').value||window.ME?.username);});
$e('displayName').addEventListener('input',()=>paintAvatar($e('displayName').value||window.ME?.username));
$e('profileBio').addEventListener('input',updateCount);
$e('profileForm').addEventListener('submit',async e=>{
  e.preventDefault();if(!window.ME)return;
  const btn=$e('saveProfile');btn.disabled=true;btn.textContent='Saving…';
  const res=await api('/api/profile/me',{display_name:$e('displayName').value,bio:$e('profileBio').value,avatar:avatarData,profile_theme:$e('profileTheme').value});
  btn.disabled=false;btn.textContent='Save profile';
  if(!res.ok){$e('profileSaveState').textContent=res.data.error||'Could not save profile';return;}
  $e('profileSaveState').textContent='Saved · your public profile is updated';
  if(window.ME){window.ME.display_name=res.data.display_name;window.ME.avatar=res.data.avatar;paintAuth();}
  toast('Profile updated');if(onboarding)showWelcome();
});

function showWelcome(){const modal=$e('signupWelcome');if(!modal)return;modal.hidden=false;if(typeof confetti==='function')setTimeout(()=>confetti(window.innerWidth/2,window.innerHeight/3,42),180);}
if($e('skipProfileSetup'))$e('skipProfileSetup').addEventListener('click',showWelcome);
if($e('signupWelcomeClose'))$e('signupWelcomeClose').addEventListener('click',()=>$e('signupWelcome').hidden=true);
if($e('signupWelcome'))$e('signupWelcome').addEventListener('click',e=>{if(e.target.id==='signupWelcome')e.currentTarget.hidden=true;});
document.addEventListener('me',loadProfile);
if(window.ME_LOADED)loadProfile();
