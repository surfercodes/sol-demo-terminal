const $e = id => document.getElementById(id);
let avatarData = null, profileLoaded = false;
function paintAvatar(name) { $e('editAvatar').innerHTML = avatarData ? `<img src="${esc(avatarData)}" alt="Profile picture">` : `<span>${esc((name||'?').slice(0,1).toUpperCase())}</span>`; }
function updateCount(){ $e('bioCount').textContent=String($e('profileBio').value.length); }
async function loadProfile(){
  if(!window.ME){$e('profileSaveState').textContent='Log in to edit your profile.';$e('saveProfile').disabled=true;return;}
  try{const r=await fetch('/api/profile/me');if(!r.ok)throw new Error('Could not load profile');const d=await r.json();$e('displayName').value=d.display_name||d.username;$e('profileBio').value=d.bio||'';avatarData=d.avatar||null;
    const themes={theme_slate:'Slate · Starter',theme_ocean:'Ocean',theme_ember:'Ember',theme_gold:'Gold',theme_legend:'Legend'};
    const select=$e('profileTheme');select.innerHTML='';(d.available_themes||['theme_slate']).forEach(t=>{const o=document.createElement('option');o.value=t;o.textContent=themes[t]||t;o.selected=t===(d.profile_theme||'theme_slate');select.appendChild(o);});paintAvatar(d.display_name||d.username);updateCount();profileLoaded=true;}
  catch(e){toast(e.message);}
}
async function fileToAvatar(file){
  if(!file || !/^image\/(png|jpeg|webp)$/.test(file.type)){toast('Choose a PNG, JPG or WebP image');return;}
  const img=new Image(), url=URL.createObjectURL(file);
  img.onload=()=>{const canvas=document.createElement('canvas');canvas.width=256;canvas.height=256;const ctx=canvas.getContext('2d');const side=Math.min(img.width,img.height);const sx=(img.width-side)/2,sy=(img.height-side)/2;ctx.drawImage(img,sx,sy,side,side,0,0,256,256);canvas.toBlob(blob=>{URL.revokeObjectURL(url);if(!blob){toast('Could not process image');return;}if(blob.size>140000){toast('Image is still too large. Choose a smaller image.');return;}const reader=new FileReader();reader.onload=()=>{avatarData=reader.result;paintAvatar($e('displayName').value||window.ME.username);};reader.readAsDataURL(blob);},'image/webp',.82);};
  img.onerror=()=>{URL.revokeObjectURL(url);toast('Could not open that image');};img.src=url;
}
$e('avatarFile').addEventListener('change',e=>fileToAvatar(e.target.files[0]));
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
  toast('Profile updated');
});
document.addEventListener('me',loadProfile);
if(window.ME_LOADED)loadProfile();
