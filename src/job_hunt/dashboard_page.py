"""The dashboard's one HTML page: inline CSS and JS, no build step, no outside request (fonts, CDNs).

Layout A: the inbox on the left, the selected job on the right (stacked on a phone). Everything it shows comes from
the JSON endpoints in dashboard.py. All text from the database goes through esc() before it reaches innerHTML.
"""

_HTML = r"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Job hunt</title>
<style>
:root{--bg:#f5f6f8;--panel:#fff;--fg:#17202b;--muted:#5d6878;--line:#dde1e7;--accent:#2453c9;--accent-soft:#e7edfb;
--good:#1d7a4b;--good-soft:#e2f3ea;--warn:#9a6200;--warn-soft:#fbf0dc;--bad:#b3261e;--bad-soft:#fbe7e5;--hover:#eef1f5;
--f:system-ui,-apple-system,"Segoe UI",sans-serif;--mono:ui-monospace,"Cascadia Mono",Consolas,monospace}
@media (prefers-color-scheme:dark){:root{--bg:#12161c;--panel:#1a2029;--fg:#e6eaf0;--muted:#9aa5b4;--line:#2c3440;
--accent:#7ea2ff;--accent-soft:#22304f;--good:#5fd39a;--good-soft:#173527;--warn:#f0b54d;--warn-soft:#3a2d14;
--bad:#ff8a80;--bad-soft:#3d1c1a;--hover:#222a35}}
*{box-sizing:border-box}
[hidden]{display:none!important}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 var(--f);padding:12px max(16px,env(safe-area-inset-left)) 40px}
h2{margin:0;font-size:20px}
button{font:inherit;color:inherit;cursor:pointer;border:1px solid var(--line);background:var(--panel);border-radius:6px;padding:6px 10px}
button:hover{background:var(--hover)}
button:disabled{opacity:.5;cursor:default}
button:focus-visible,a:focus-visible,input:focus-visible,textarea:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
a{color:var(--accent)}
.wrap{max-width:1240px;margin:0 auto;display:flex;flex-direction:column;gap:12px}
.bar{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;border-bottom:1px solid var(--line);padding-bottom:8px}
.tabs{display:flex;gap:4px;flex-wrap:wrap}
.tab{border:none;background:none;padding:6px 10px;border-radius:999px;color:var(--muted)}
.tab[aria-selected=true]{background:var(--fg);color:var(--bg)}
.tab .n{font-family:var(--mono);font-size:12px;margin-left:4px;opacity:.8}
.search{flex:1 1 200px;max-width:320px;padding:6px 10px;border:1px solid var(--line);border-radius:6px;background:var(--panel);color:var(--fg);font:inherit}
.sync{margin-left:auto;color:var(--bad);font-size:12.5px}
.A{display:grid;grid-template-columns:minmax(0,380px) minmax(0,1fr);gap:12px;align-items:start}
.list{background:var(--panel);border:1px solid var(--line);border-radius:8px;overflow:auto;max-height:calc(100vh - 110px);position:sticky;top:8px}
.grp{font-size:11px;letter-spacing:.07em;text-transform:uppercase;color:var(--muted);font-weight:600;padding:7px 12px;background:var(--hover);border-bottom:1px solid var(--line)}
.row{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:2px 10px;padding:8px 12px;border-bottom:1px solid var(--line);cursor:pointer;align-items:center}
.row:hover{background:var(--hover)}
.row.sel{background:var(--accent-soft);box-shadow:inset 3px 0 var(--accent)}
.row .t{font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.row .m{grid-column:2 / 4;font-size:12px;color:var(--muted);display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.star{border:none;background:none;padding:0 4px;font-size:18px;line-height:1;color:var(--muted)}
.star.on{color:#d19a00}
.score{font-family:var(--mono);font-size:13px;min-width:30px;text-align:center;padding:2px 6px;border-radius:5px;display:inline-block}
.s7{background:var(--good-soft);color:var(--good)}.s6{background:var(--accent-soft);color:var(--accent)}
.s5{background:var(--warn-soft);color:var(--warn)}.s4{background:var(--hover);color:var(--muted)}
.pill{font-size:11.5px;padding:1px 7px;border-radius:999px;border:1px solid var(--line);color:var(--muted);white-space:nowrap}
.pill.flag{border-color:var(--warn);color:var(--warn)}.pill.pass{border-color:var(--good);color:var(--good)}
.detail{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:16px;display:flex;flex-direction:column;gap:12px;min-width:0}
.head{display:flex;gap:12px;align-items:flex-start}
.head .star{margin-left:auto;font-size:24px}
.muted{color:var(--muted)}.small{font-size:12.5px}
.panes{display:flex;gap:4px;border-bottom:1px solid var(--line)}
.pane{border:none;border-bottom:2px solid transparent;border-radius:0;background:none;padding:6px 12px;color:var(--muted)}
.pane[aria-selected=true]{border-bottom-color:var(--accent);color:var(--fg);font-weight:600}
.acts{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.sec{display:flex;flex-direction:column;gap:6px}
.lab{font-size:11px;letter-spacing:.07em;text-transform:uppercase;color:var(--muted);font-weight:600}
.why{background:var(--hover);border-radius:6px;padding:8px 10px}
.reasons{display:flex;flex-wrap:wrap;gap:6px}
.reasons button{font-size:12.5px;padding:4px 9px;border-radius:999px}
.reasons button kbd{font-family:var(--mono);font-size:11px;color:var(--muted);margin-right:4px}
.reasons button:hover{border-color:var(--bad);color:var(--bad);background:var(--bad-soft)}
.primary{background:var(--accent);border-color:var(--accent);color:var(--bg);font-weight:600}
.primary:hover{background:var(--accent);filter:brightness(1.08)}
.okbtn{border-color:var(--good);color:var(--good);font-weight:600}
.okbtn:hover{background:var(--good-soft)}
.danger{border-color:var(--bad);color:var(--bad);font-weight:600}
.files{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.file{display:inline-flex;gap:6px;align-items:center;font-size:12.5px;padding:4px 9px;border-radius:6px;background:var(--hover);text-decoration:none;color:inherit}
.file.ready{background:var(--good-soft);color:var(--good)}
.file.bad{background:var(--bad-soft);color:var(--bad)}
.err{color:var(--bad);font-size:12.5px;margin-left:6px}
.dot{width:7px;height:7px;border-radius:50%;background:var(--warn);animation:pulse 1s infinite alternate}
@keyframes pulse{to{opacity:.3}}
@media (prefers-reduced-motion:reduce){.dot{animation:none}}
.keys{font-size:12px;color:var(--muted)}
.keys kbd{font-family:var(--mono);border:1px solid var(--line);border-radius:4px;padding:0 4px;background:var(--panel)}
.desc{white-space:pre-wrap;color:var(--muted);font-size:13px;max-height:260px;overflow:auto;border-top:1px solid var(--line);padding-top:8px}
.other{display:flex;gap:6px;flex-wrap:wrap}
.other input{flex:1 1 220px;padding:6px 10px;border:1px solid var(--line);border-radius:6px;background:var(--panel);color:var(--fg);font:inherit}
.cvgrid{display:grid;grid-template-columns:minmax(0,1fr);gap:12px}
.cvgrid.withform{grid-template-columns:minmax(0,440px) minmax(0,1fr);align-items:start}
.row .cvl{grid-column:2 / 4;display:flex;gap:4px;flex-wrap:wrap}
.cvf{border:none;margin:0;padding:0;display:flex;flex-direction:column;gap:14px;min-width:0}
.cvf textarea{width:100%;resize:vertical;padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:var(--panel);color:var(--fg);font:13px/1.45 var(--f)}
.cvf textarea.over{border-color:var(--bad);background:var(--bad-soft)}
.locked{background:var(--hover);border-left:3px solid var(--muted);padding:6px 8px;border-radius:4px;font-size:13px}
.locked .lab{display:block}
.cvco{border:1px solid var(--line);border-radius:6px;padding:8px;display:flex;flex-direction:column;gap:6px}
.cvpj{margin-left:6px;padding-left:8px;border-left:2px solid var(--line);display:flex;flex-direction:column;gap:6px}
.cvtog{display:flex;gap:6px;align-items:center;cursor:pointer}
.off>.cvtog,.off>.cvhd .cvtog{color:var(--muted)}
.cvhd{display:flex;gap:6px;align-items:center;justify-content:space-between}
.cvbl{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:6px}
.cvbl li{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:6px;align-items:start}
.cvbl li.off .t{color:var(--muted);font-size:12.5px;text-decoration:line-through}
.cvbt{display:flex;gap:3px}.cvbt button{padding:2px 7px;font-size:12px}
.chips{display:flex;flex-wrap:wrap;gap:4px}
.chip{font-size:12px;padding:2px 8px;border-radius:999px;color:var(--muted)}
.chip.on{border-color:var(--accent);color:var(--accent);background:var(--accent-soft)}
.cvprevcol{position:sticky;top:8px;display:flex;flex-direction:column;gap:6px;min-width:0}
.cvpage{background:#fff;color:#1b1b1b;border:1px solid var(--line);border-radius:6px;padding:26px 30px;font:13px/1.5 var(--f);max-height:80vh;overflow:auto}
.cvpage .cvname{font:600 24px/1.2 Georgia,"Times New Roman",serif}
.cvpage .cvsub{color:#555}
.cvpage h4{margin:14px 0 4px;font-size:11.5px;letter-spacing:.08em;text-transform:uppercase;border-bottom:1px solid #ccc;padding-bottom:2px}
.cvpage p{margin:3px 0;white-space:pre-line}
.cvpage ul{margin:2px 0 6px;padding-left:18px}
.cvpage .cvco-h{display:flex;justify-content:space-between;gap:8px;margin-top:8px}
.cvpage .cvpj-h{font-style:italic;margin-top:4px}
.cvpage .d{color:#666;white-space:nowrap}
iframe.pdf{width:100%;height:72vh;min-height:420px;border:1px solid var(--line);border-radius:6px;background:#fff}
textarea.letter{width:100%;min-height:340px;resize:vertical;padding:10px;border:1px solid var(--line);border-radius:6px;background:var(--panel);color:var(--fg);font:14px/1.5 var(--f)}
.chk{margin:0;padding-left:18px}.chk .e{color:var(--bad)}.chk .w{color:var(--warn)}
.toast{position:fixed;left:50%;transform:translateX(-50%);bottom:calc(16px + env(safe-area-inset-bottom,0px));background:var(--fg);color:var(--bg);padding:9px 14px;border-radius:8px;display:flex;gap:12px;align-items:center;z-index:5;max-width:calc(100% - 32px)}
.toast button{background:none;border-color:var(--bg);color:var(--bg);padding:3px 9px}
.toast.leave{bottom:calc(72px + env(safe-area-inset-bottom,0px))}
.empty{padding:30px;text-align:center;color:var(--muted)}
@media (max-width:760px){.A{grid-template-columns:minmax(0,1fr)}.list{max-height:300px;position:static}.cvgrid.withform{grid-template-columns:minmax(0,1fr)}.cvprevcol{position:static}}
</style>
<div class="wrap">
  <div class="bar">
    <div class="tabs" id="tabs" role="tablist"></div>
    <input class="search" id="q" placeholder="Search title or company" aria-label="Search" autocomplete="off">
    <span class="sync" id="sync"></span>
  </div>
  <main class="A"><div class="list" id="list" role="listbox" aria-label="Jobs"></div><div class="detail" id="detail"></div></main>
</div>
<div class="toast" id="toast" hidden></div>
<div class="toast leave" id="leave" hidden role="alert"><span id="leavemsg">Your letter has unsaved edits.</span><button data-act="keepediting">Keep editing</button><button data-act="discard">Discard them</button></div>
<script>
"use strict";
const REASONS=[["location","Wrong location"],["duplicate","Duplicate"],["dead","Dead link"],["not_a_job","Not a job"],["field","Not my field"],["seniority","Wrong seniority"],["pay","Pay too low"],["other","Other…"]];
const TABS={review:"To review",applied:"Applied",skipped:"Not interested",all:"All"};
const WORDS={queued:"queued, starts within a minute",running:"working…",done:"done",failed:"failed"};
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const S={tab:"review",q:"",sel:null,pane:"job",list:{jobs:[],counts:{},starred:0},job:null,letter:null,confirm:null,confirmAt:0,
  otherOpen:false,undo:null,poll:null,open:new Set(),toastT:null,confirmT:null,qT:null,pdfV:Date.now(),leave:null,
  letterTouched:false,saving:false,marking:false,jobP:null,cv:null,cvTouched:false,cvPdf:false};
/* the letter being edited is S.letter; S.letter.dirty means the box holds text that isn't saved yet */
function letterDirty(){return !!(S.letter&&S.letter.dirty&&S.letter.forJob===S.sel)}
/* the CV form being edited is S.cv (its view is the form's answer as it stands); dirty means edits not saved yet */
function cvDirty(){return !!(S.cv&&S.cv.dirty&&S.cv.forJob===S.sel)}
function dirty(){return letterDirty()||cvDirty()}
function askLeave(go){S.leave=go;$("#leavemsg").textContent=cvDirty()?"Your CV has unsaved edits.":"Your letter has unsaved edits.";$("#leave").hidden=false}

async function api(path,body){
  const opt=body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)};
  try{const r=await fetch(path,opt);let d=null;try{d=await r.json()}catch(e){}return{ok:r.ok,code:r.status,data:d||{}}}
  catch(e){return{ok:false,code:0,data:{error:"Can't reach the server."}}}
}
function readHash(){
  const p=new URLSearchParams(location.hash.slice(1));
  if(Object.hasOwn(TABS,p.get("tab")))S.tab=p.get("tab");
  const j=parseInt(p.get("job"),10);S.sel=Number.isFinite(j)?j:null;
  if(["job","cv","letter"].includes(p.get("pane")))S.pane=p.get("pane");
}
function writeHash(){
  const p=new URLSearchParams({tab:S.tab});
  if(S.sel!=null){p.set("job",S.sel);p.set("pane",S.pane)}
  history.replaceState(null,"","#"+p);
}
function toast(msg,undo){
  const t=$("#toast");clearTimeout(S.toastT);S.undo=undo||null;
  t.innerHTML="<span>"+esc(msg)+"</span>"+(undo?'<button data-act="toastundo">Undo</button>':"");t.hidden=false;
  S.toastT=setTimeout(()=>{t.hidden=true;S.undo=null},6000);
}
function sync(msg){$("#sync").textContent=msg||""}

/* ---------- list ---------- */
async function loadList(){
  const tab=S.tab,q=S.q;
  const r=await api("/api/jobs?tab="+tab+"&q="+encodeURIComponent(q));
  if(tab!==S.tab||q!==S.q)return;   /* a newer tab or search is already loading: this answer is stale */
  if(!r.ok){sync("Can't load the list: "+(r.data.error||r.code));return}
  sync("");S.list=r.data;renderTabs();renderList();
}
function renderTabs(){
  $("#tabs").innerHTML=Object.entries(TABS).map(([t,n])=>`<button class="tab" role="tab" aria-selected="${t===S.tab}" data-tab="${t}">${n}<span class="n">${S.list.counts[t]??""}</span></button>`).join("");
}
function rowHtml(j){
  const sc=Math.min(7,Math.max(4,j.score));
  return `<div class="row${j.id===S.sel?" sel":""}" data-sel="${j.id}" role="option"><span class="score s${sc}">${j.score}</span><span class="t">${esc(j.title)}</span>`
   +`<button class="star${j.starred?" on":""}" data-star="${j.id}" aria-label="${j.starred?"Unstar":"Star"}" title="${j.starred?"Unstar":"Star"}">${j.starred?"★":"☆"}</button>`
   +`<div class="m">${esc(j.company)} · ${esc(j.run_date)}${j.favorite?' <span title="The scorer\'s favorite">⭐</span>':""}`
   +`${j.label?' <span class="pill">'+(j.label==="applied"?"Applied":"Not interested")+"</span>":""}${S.tab==="skipped"&&j.reason?" · "+esc(j.reason):""}</div>`
   +(j.draft?`<div class="cvl"><span class="pill pass">CV drafted</span>${j.pdf?'<span class="pill pass">PDF</span>':""}${j.editable?'<span class="pill">Editable</span>':""}</div>`:"")+"</div>";
}
function renderList(){
  const jobs=S.list.jobs;let html;
  if(!jobs.length)html='<div class="empty">'+(S.q?"No match.":S.tab==="review"?"Nothing to review. You're done for now.":"Nothing here.")+"</div>";
  else if(S.tab==="review"&&S.list.starred>0){
    const st=jobs.filter(j=>j.starred),rest=jobs.filter(j=>!j.starred);
    html=`<div class="grp">Starred · ${st.length}</div>`+st.map(rowHtml).join("")+(rest.length?`<div class="grp">Others · ${rest.length}</div>`+rest.map(rowHtml).join(""):"");
  }else html=jobs.map(rowHtml).join("");
  $("#list").innerHTML=html;
  const sel=$(".row.sel");if(sel)sel.scrollIntoView({block:"nearest"});
}

/* ---------- selecting and loading a job ---------- */
function selectJob(id,force){
  if(S.sel===id&&S.job)return;
  if(!force&&dirty()){askLeave(()=>selectJob(id,true));return}   /* unsaved letter or CV: ask in the page first */
  S.sel=id;S.job=null;S.letter=null;S.cv=null;S.cvTouched=false;S.confirm=null;S.otherOpen=false;S.letterTouched=false;stopPoll();
  writeHash();renderList();renderDetail();
  S.jobP=id!=null?loadJob():null;
}
function ready(){return S.jobP||Promise.resolve()}
async function loadJob(quiet){
  const id=S.sel;if(id==null)return;
  const r=await api("/api/jobs/"+id);
  if(S.sel!==id)return;
  if(!r.ok){S.job=null;$("#detail").innerHTML='<div class="empty">'+esc(r.data.error||"Can't load this job.")+"</div>";return}
  S.job=r.data;S.pdfV=Date.now();
  S.open=new Set(S.job.actions.filter(a=>a.state==="queued"||a.state==="running").map(a=>a.id));
  quiet?paintLive():renderDetail();
  if(S.job.busy)startPoll();
  if(S.pane==="letter")openLetter(false);
  if(S.pane==="cv")openCv(false);
}
/* A background update (a poll, a job finishing) must never rebuild a box the owner is typing in or steal its focus:
   with a field focused or the letter open, only the tab marks and the status area are repainted. */
function paintLive(){
  const ae=document.activeElement,editing=ae&&$("#detail").contains(ae)&&(ae.tagName==="INPUT"||ae.tagName==="TEXTAREA");
  if(editing||(S.pane==="letter"&&$("#ltext"))||(S.pane==="cv"&&$("#cvform"))){
    const p=$(".panes");if(p&&S.job)p.innerHTML=panesHtml(S.job);
    const lv=$("#live");if(lv&&S.job&&S.pane==="job")lv.innerHTML=liveHtml(S.job);
    const ct=$("#cvtop");if(ct&&S.job&&S.pane==="cv")ct.innerHTML=cvTopHtml(S.job);   /* the form and preview stay */
    return;
  }
  renderDetail();
}

/* ---------- the detail ---------- */
function pillsHtml(j){
  return [j.location&&`<span class="pill">${esc(j.location)}</span>`,j.seniority&&`<span class="pill">${esc(j.seniority)}</span>`,
    j.pay&&`<span class="pill">${esc(j.pay)}</span>`,...(j.flags||[]).map(f=>`<span class="pill flag">${esc(f)}</span>`)].filter(Boolean).join("");
}
function filesHtml(j){
  const f=[];
  if(j.files.cv)f.push(`<a class="file ready" href="/dl/${j.id}/cv">CV DOCX ↓</a>`);
  if(j.files.pdf)f.push(`<a class="file ready" href="/dl/${j.id}/pdf">PDF ↓</a>`);
  if(j.files.cover)f.push(`<a class="file ready" href="/dl/${j.id}/cover">Cover letter ↓</a>`);
  /* the PC's jobhunt:// link handler opens its local copy of this folder (a browser won't open file:// from here) */
  if(j.folder)f.push(`<a class="file ready" href="jobhunt://open/${esc(encodeURIComponent(j.folder))}">Open folder</a>`);
  return f.join("");
}
function actionsHtml(j){
  return j.actions.slice(0,4).map(a=>{
    const open=a.state==="queued"||a.state==="running";
    return `<div><span class="file ${a.state==="done"?"ready":a.state==="failed"?"bad":""}">${open?'<i class="dot"></i>':""}${esc(a.label)}: ${WORDS[a.state]||esc(a.state)}</span>${a.error?`<span class="err">${esc(a.error)}</span>`:""}</div>`;
  }).join("");
}
function labelHtml(j){
  if(!j.label&&j.status!=="new")return `<div class="acts"><span class="pill">This job is ${esc(j.status)}, so it can't be marked here.</span></div>`;
  if(j.label)return `<div class="acts"><span class="pill">${j.label==="applied"?"Applied":"Not interested"+(j.reason?": "+esc(j.reason):"")}</span>`
    +(j.token!=null?`<button data-act="undo">Undo <span class="small">(u)</span></button>`:"")+"</div>";
  return `<div class="acts"><button class="okbtn" data-act="applied">✓ Applied <span class="small">(a)</span></button></div>`
   +`<div class="sec"><span class="lab">Not interested, one tap</span><div class="reasons">`
   +REASONS.map(([c,n],i)=>`<button data-reason="${c}"><kbd>${i+1}</kbd>${n}</button>`).join("")+"</div>"
   +(S.otherOpen?`<div class="other"><input id="othertext" maxlength="500" placeholder="What's the reason?" aria-label="Other reason"><button class="okbtn" data-act="othersave">Save</button><button data-act="othercancel">Cancel</button></div>`:"")+"</div>";
}
function workHtml(j){
  const b=[];
  if(!j.cv.docx&&j.cv.state!=="done")b.push(`<button class="primary" data-act="queue" data-what="draft_cv">Draft CV <span class="small">(d)</span></button>`);
  if(j.cv.docx&&!j.cv.pdf)b.push(`<button data-act="queue" data-what="make_pdf">Make PDF <span class="small">(p)</span></button>`);
  if(!j.files.cover)b.push(`<button data-act="queue" data-what="draft_cover_letter">Draft cover letter <span class="small">(about $0.05)</span></button>`);
  if(/^https?:\/\//.test(j.url))b.push(`<a class="small" href="${esc(j.url)}" target="_blank" rel="noopener">Open posting ↗</a>`);
  return b.join("");
}
function liveHtml(j){return `${actionsHtml(j)}<div class="files">${filesHtml(j)}</div>`}
function panesHtml(j){
  return [["job","Job"],["cv","CV"+(j.files.pdf||j.files.cv?" ●":"")],["letter","Cover letter"+(j.files.cover?" ●":"")]]
    .map(([p,n])=>`<button class="pane" role="tab" aria-selected="${p===S.pane}" data-pane="${p}">${n}</button>`).join("");
}
function jobPane(j){
  return `<div class="acts">${pillsHtml(j)}</div><div class="why">${esc(j.why)}</div>`
   +`<div class="acts">${workHtml(j)}</div><div class="sec" id="live">${liveHtml(j)}</div>`
   +labelHtml(j)
   +`<div class="keys"><kbd>j</kbd>/<kbd>k</kbd> next/previous · <kbd>a</kbd> applied · <kbd>1</kbd>–<kbd>8</kbd> not interested with that reason · <kbd>d</kbd> draft CV · <kbd>p</kbd> make PDF · <kbd>u</kbd> undo · <kbd>/</kbd> search</div>`
   +`<div class="desc" id="desc"></div>`;
}
/* A paid action: click to arm, then a Confirm button that is in a different place (Cancel takes the first button's
   spot, so a double-click cancels) and stays disabled for about 600 ms. It repaints in place, never the whole detail. */
const COSTS={cvredraft:"$0.05–0.12",letterredraft:"$0.05"};
function confirmBtn(key,label,cost,cls){
  const armed=S.confirm===key,wait=Date.now()<S.confirmAt;
  return `<span id="slot-${key}">`+(armed
    ?`<button data-act="cancelconfirm">Cancel</button> <button class="danger" data-act="${key}go"${wait?" disabled":""}>Confirm, spend about ${cost}</button>`
    :`<button class="${cls||""}" data-act="${key}">${label} <span class="small">(about ${cost})</span></button>`)+"</span>";
}
function paintConfirm(){
  for(const key of Object.keys(COSTS)){
    const slot=$("#slot-"+key);if(!slot)continue;
    const label=key==="cvredraft"?"Redraft to edit":"Redraft";
    slot.outerHTML=confirmBtn(key,label,COSTS[key]);
  }
}
function cvTopHtml(j){
  const cv=j.cv;let top="";
  const open=j.actions.some(a=>a.action==="draft_cv"&&(a.state==="queued"||a.state==="running"));
  if(open)top='<div class="file"><i class="dot"></i>Drafting the CV…</div>';
  else if(cv.state==="failed"||cv.state==="skipped")top=`<div class="err">The last CV draft ${cv.state}: ${esc(cv.error||"no reason recorded")}</div><div class="acts"><button class="primary" data-act="queue" data-what="draft_cv">Draft CV again</button></div>`;
  else if(!cv.docx&&cv.state==="none")top='<div class="muted">No CV draft yet.</div><div class="acts"><button class="primary" data-act="queue" data-what="draft_cv">Draft CV <span class="small">(d)</span></button></div>';
  else if(!cv.docx)top='<div class="muted">The CV file isn\'t there (an older draft was moved aside).</div>';
  const acts=[];
  if(cv.docx&&!cv.pdf)acts.push(`<span class="muted">No PDF yet.</span><button data-act="queue" data-what="make_pdf">Make PDF <span class="small">(p)</span></button>`);
  if(cv.docx&&!cv.editable&&!open)acts.push(confirmBtn("cvredraft","Redraft to edit","$0.05–0.12"));
  if(cv.editable&&cv.pdf)acts.push(`<span style="margin-left:auto" class="acts"><button data-act="cvshow" data-what="html" aria-pressed="${!S.cvPdf}"${S.cvPdf?"":" disabled"}>Live preview</button><button data-act="cvshow" data-what="pdf" aria-pressed="${S.cvPdf}"${S.cvPdf?" disabled":""}>PDF</button></span>`);
  return `${top}<div class="acts">${acts.join("")}</div><div class="files">${filesHtml(j)}</div>`;
}
function pdfFrame(j){return j.cv.pdf?`<iframe class="pdf" title="CV PDF" src="/pdf/${j.id}?v=${S.pdfV}"></iframe>`:""}
function cvPane(j){
  return `<div class="sec" id="cvtop">${cvTopHtml(j)}</div>`+(j.cv.editable?cvEditorHtml(j):`<div>${pdfFrame(j)}</div>`);
}
/* ---------- the CV editor (option A): the form on the left, a live preview on the right ---------- */
function cvEditorHtml(j){
  const C=S.cv&&S.cv.forJob===j.id?S.cv:null;
  if(!C)return '<div class="muted">Loading the editor…</div>';
  if(C.err)return `<div class="err">${esc(C.err)}</div><div class="acts"><button data-act="cvretry">Try again</button></div><div>${pdfFrame(j)}</div>`;
  return `<div class="cvgrid withform" id="cvgrid"><aside id="cvform">${cvFormInner()}</aside>`
   +`<div class="cvprevcol" id="cvprev">${S.cvPdf&&j.cv.pdf?pdfFrame(j):cvPreviewHtml()}</div></div>`;
}
function cvAt(path){return path.split(".").reduce((o,k)=>o==null?o:o[k],S.cv.view)}
/* The summary splits around the locked sentence when it's there once: the sentence is shown, not edited. */
function sumParts(v){
  const s=v.summary;if(!s.locked_sentence||!s.locked_intact)return null;
  const i=s.parts.findIndex(p=>p.locked);if(i<0)return null;
  return {pre:s.parts.slice(0,i).map(p=>p.text).join(""),lock:s.parts[i].text,post:s.parts.slice(i+1).map(p=>p.text).join("")};
}
/* The server's CV answer: the view, plus the preview's page and the caps, which can change with the draft (a restored
   version brings its own master). */
function useView(C,data){
  const {page,limits,...view}=data;if(page)C.page=page;if(limits)C.limits=limits;
  C.view=view;C.sum=sumParts(view);C.dirty=false;C.sumEdited=false;C.stale=false;C.fieldErrors=[];
}
/* Characters as the server counts them: code points, not UTF-16 units (an astral letter is one). */
function cpLen(t){let n=0;for(const _ of t)n++;return n}
async function openCv(force){
  const j=S.job;if(!j||!j.cv.editable)return;
  if(S.cv&&S.cv.forJob===S.sel&&!force)return;
  if(cvDirty())return;   /* never replace edits the owner made */
  const id=S.sel,r=await api(`/api/jobs/${id}/cv`);
  if(S.sel!==id||cvDirty())return;
  if(!r.ok)S.cv={forJob:id,err:r.data.error||"Can't load the CV."};
  else{S.cv={forJob:id,msg:"",bad:false,errors:[],warnings:[],saving:false};useView(S.cv,r.data)}
  if(S.pane==="cv")renderDetail();
}
function rowsFor(t){return Math.max(2,Math.min(12,Math.ceil((t||"").length/58)))}
function cvTa(attr,text,label,cap){
  return `<textarea ${attr} rows="${rowsFor(text)}" aria-label="${esc(label)}"${cpLen(text)>cap?' class="over"':""}>${esc(text)}</textarea>`;
}
/* labelHtml is markup: every caller escapes what it puts in it. */
function cvTog(path,shown,labelHtml){return `<label class="cvtog"><input type="checkbox" data-cvtog="${path}"${shown?" checked":""}>${labelHtml}</label>`}
function cvMoves(path,i,n,can){
  return `<span class="cvbt"><button type="button" data-cvmove="${path}" data-i="${i}" data-d="-1"${can&&i>0?"":" disabled"} aria-label="Move up" title="Move up">↑</button>`
   +`<button type="button" data-cvmove="${path}" data-i="${i}" data-d="1"${can&&i<n-1?"":" disabled"} aria-label="Move down" title="Move down">↓</button>`;
}
function cvBullets(path,list){
  const cap=S.cv.limits.bullet;
  return `<ul class="cvbl">`+list.map((b,i)=>`<li class="${b.shown?"":"off"}">`
   +(b.shown?cvTa(`data-cvtext="${path}.${i}"`,b.text,"Bullet",cap):`<span class="t">${esc(b.text)}</span>`)
   +cvMoves(path,i,list.length,b.shown)
   +`<button type="button" data-cvtog="${path}.${i}">${b.shown?"Hide":"Show"}</button></span></li>`).join("")+"</ul>";
}
function cvFormInner(){
  const C=S.cv,v=C.view,sp=C.sum,cap=C.limits.summary;
  let h=`<div class="sec"><div class="acts"><button class="primary" id="cvsave" data-act="cvsave">Save</button><span class="small" id="cvmsg"></span></div>`
   +`<div class="acts" id="cvvers"></div><ul class="chk" id="cvchecks"></ul></div>`;
  h+=`<fieldset class="cvf" id="cvfs"${C.saving?" disabled":""}><div class="sec"><span class="lab">Summary</span>`;
  if(sp)h+=cvTa(`id="cvsum-pre" placeholder="Optional: text before the locked sentence"`,sp.pre,"Summary, before the locked sentence",cap)
    +`<div class="locked" title="The one sentence that states your years of experience. Every draft checks it, so it isn't edited here."><span class="lab">Locked sentence</span>${esc(sp.lock)}</div>`
    +cvTa(`id="cvsum-post" placeholder="The rest of the summary"`,sp.post,"Summary, after the locked sentence",cap);
  else h+=cvTa('id="cvsum-all"',v.summary.text,"Summary",cap)
    +(v.summary.locked_sentence&&v.summary.locked_intact===false?`<div class="small err">The locked sentence isn't in the summary exactly once: “${esc(v.summary.locked_sentence)}”</div>`:"");
  h+=`<span class="small muted" id="cvsumn"></span></div><div class="sec"><span class="lab">Experience</span>`;
  v.companies.forEach((c,ci)=>{
    h+=`<div class="cvco${c.shown?"":" off"}">`+cvTog(`companies.${ci}`,c.shown,`<span><b>${esc(c.name)}</b> · ${esc(c.role)}</span>`);
    if(!c.shown){h+="</div>";return}
    if(c.transferable)h+='<div class="small muted">Shows its transferable bullets as they are.</div>';
    else{
      h+=cvBullets(`companies.${ci}.bullets`,c.bullets);
      c.projects.forEach((p,pi)=>{
        h+=`<div class="cvpj${p.shown?"":" off"}">`+cvTog(`companies.${ci}.projects.${pi}`,p.shown,esc(p.name))
         +(p.shown?cvBullets(`companies.${ci}.projects.${pi}.bullets`,p.bullets):"")+"</div>";
      });
    }
    h+="</div>";
  });
  h+=`</div><div class="sec"><span class="lab">Skills: order and what shows</span>`;
  v.skills.forEach((k,i)=>{
    h+=`<div class="cvco${k.shown?"":" off"}"><div class="cvhd">${cvTog(`skills.${i}`,k.shown,`<b>${esc(k.label)}</b>`)}${cvMoves("skills",i,v.skills.length,true)}</span></div>`
     +(k.shown?`<div class="chips">`+k.items.map((it,n)=>`<button type="button" class="chip${it.shown?" on":""}" data-cvtog="skills.${i}.items.${n}" aria-pressed="${it.shown}">${esc(it.name)}</button>`).join("")+"</div>":"")+"</div>";
  });
  h+="</div>";
  if(v.soft_skills.length)h+=`<div class="sec"><span class="lab">Soft skills</span>`+v.soft_skills.map((x,i)=>cvTog(`soft_skills.${i}`,x.shown,esc(x.category))).join("")+"</div>";
  if(v.credits.length)h+=`<div class="sec"><span class="lab">Credits</span>`+v.credits.map((x,i)=>cvTog(`credits.${i}`,x.shown,esc(x.title))).join("")+"</div>";
  return h+"</fieldset>";
}
function cvPreviewHtml(){
  const C=S.cv,v=C.view,P=C.page,on=a=>a.filter(x=>x.shown);
  const ul=a=>a.length?"<ul>"+a.map(t=>`<li>${esc(t)}</li>`).join("")+"</ul>":"";
  let h=`<div class="cvpage"><div class="cvname">${esc(P.name)}</div><div class="cvsub">${esc([P.title,P.location].filter(Boolean).join(" · "))}</div>`;
  if(v.summary.text.trim())h+=`<h4>Summary</h4><p>${esc(v.summary.text.trim())}</p>`;
  const cos=on(v.companies);
  if(cos.length)h+="<h4>Experience</h4>"+cos.map(c=>{
    const pc=P.companies[c.index]||{};
    let x=`<div class="cvco-h"><span><b>${esc(c.name)}</b> · ${esc(c.role)}</span><span class="d">${esc(pc.dates||"")}</span></div>`;
    if(c.transferable)return x+ul(pc.transferable_bullets||[]);
    x+=ul(on(c.bullets).map(b=>b.text.trim()));
    on(c.projects).forEach(p=>{x+=`<div class="cvpj-h">${esc(p.name)}</div>`+ul(on(p.bullets).map(b=>b.text.trim()))});
    return x;
  }).join("");
  const sk=on(v.skills).map(k=>[k.label,on(k.items).map(i=>i.name)]).filter(([,i])=>i.length);
  if(sk.length)h+="<h4>Skills</h4>"+sk.map(([l,i])=>`<p><b>${esc(l)}</b>: ${esc(i.join(", "))}</p>`).join("");
  const ss=on(v.soft_skills);
  if(ss.length)h+="<h4>Soft skills</h4>"+ss.map(x=>`<p><b>${esc(x.category)}</b>: ${esc(x.description)}</p>`).join("");
  const cr=on(v.credits);
  if(cr.length)h+="<h4>Credits</h4>"+ul(cr.map(x=>x.title));
  if(P.education.length)h+="<h4>Education</h4>"+P.education.map(e=>`<p><b>${esc(e.institution)}</b>${e.degree?" · "+esc(e.degree):""} <span class="d">${esc(e.dates)}</span></p>`).join("");
  return h+'</div><div class="small muted">A live preview of what you edit. Save rebuilds the DOCX and the PDF in your template, the exact page.</div>';
}
function fmtWhen(iso){const d=new Date(iso);return isNaN(d)?"":d.toLocaleString([],{dateStyle:"medium",timeStyle:"short"})}
/* What the server would refuse for length: the texts edited in this form, shown or hidden (an untouched text is never
   checked there either). */
function cvOver(){
  const C=S.cv,L=C.limits;let n=C.sumEdited&&cpLen(C.view.summary.text)>L.summary?1:0;
  const walk=bs=>bs.forEach(b=>{if(b.edited&&cpLen(b.text)>L.bullet)n++});
  C.view.companies.forEach(c=>{walk(c.bullets);c.projects.forEach(p=>walk(p.bullets))});
  return n;
}
/* Save, the message, the version picker and the checks are repainted in place: the fields are never rebuilt while
   the owner types, so the caret stays where it is. */
function paintCvMeta(){
  const C=S.cv,b=$("#cvsave");if(!C||!C.view||!b)return;
  b.disabled=!C.dirty||C.saving;b.textContent=C.saving?"Saving… (a few seconds)":"Save";
  const m=$("#cvmsg");m.textContent=C.msg||(C.dirty?"Unsaved edits.":"");m.className="small "+(C.bad?"err":"muted");
  const n=$("#cvsumn"),cap=C.limits.summary,len=cpLen(C.view.summary.text);
  if(n){n.textContent=len>cap*0.9?`${len} / ${cap} characters`:"";n.className="small "+(len>cap?"err":"muted")}
  const vs=C.view.versions||[],key=[vs.map(x=>x.n).join(","),C.dirty,C.stale,C.saving].join("|"),box=$("#cvvers");
  if(box.dataset.k!==key){
    box.dataset.k=key;
    box.innerHTML=(C.stale||C.dirty?`<button data-act="cvreload">${C.stale?"Reload the draft":"Discard edits"}</button>`:"")
     +(vs.length?`<select id="cvver" aria-label="Version to go back to">${vs.map(x=>`<option value="${x.n}">Version ${x.n} · ${esc(fmtWhen(x.modified))}</option>`).join("")}</select>`
       +`<button data-act="cvrestore" id="cvrestore"${C.dirty||C.saving?' disabled title="Save or discard your edits first"':""}>Back to version ${vs[0].n}</button>`:"");
  }
  $("#cvchecks").innerHTML=[...(C.fieldErrors||[]).map(e=>`<li class="e">${esc((e.loc||[]).join(" › "))}: ${esc(e.msg)}</li>`),
    ...(C.errors||[]).map(e=>`<li class="e">${esc(e)}</li>`),...(C.warnings||[]).map(w=>`<li class="w">${esc(w)}</li>`)].join("");
}
function paintCvPreview(){const p=$("#cvprev");if(p&&!(S.cvPdf&&S.job&&S.job.cv.pdf))p.innerHTML=cvPreviewHtml()}
/* After a Save or a Back to version: the preview column again, in the mode he picked. The PDF frame gets the new ?v=
   (S.pdfV), or the live preview when the PDF is gone; the switch above it follows. */
function paintCvAfter(){
  const p=$("#cvprev");if(!p||!S.cv||!S.cv.view||!S.job)return;
  if(S.cvPdf&&!S.job.cv.pdf)S.cvPdf=false;
  p.innerHTML=S.cvPdf?pdfFrame(S.job):cvPreviewHtml();
  const ct=$("#cvtop");if(ct)ct.innerHTML=cvTopHtml(S.job);
}
function repaintCv(focusSel){
  const f=$("#cvform");if(!f||!S.cv||!S.cv.view)return;
  f.innerHTML=cvFormInner();
  if(focusSel){const el=f.querySelector(focusSel);if(el&&!el.disabled)el.focus()}
  paintCvPreview();paintCvMeta();
}
function cvEdited(){S.cv.dirty=true;S.cv.msg="";S.cv.bad=false;paintCvMeta();paintCvPreview()}
function anyOn(it){return (it.bullets||[]).some(b=>b.shown)||(it.projects||[]).some(p=>p.shown&&anyOn(p))}
/* Showing a company, project or skill group with nothing on inside turns all of it on (an empty one shows nothing).
   One that still has its picks (hidden in this form, or earlier) gets them back as they were. */
function wakeUp(it){
  if(it.items){if(!it.items.some(x=>x.shown))it.items.forEach(x=>x.shown=true);return}
  if(it.bullets&&!anyOn(it)){it.bullets.forEach(b=>b.shown=true);(it.projects||[]).forEach(p=>{p.shown=true;wakeUp(p)})}
}
function cvToggle(path){
  const it=cvAt(path);if(!it||S.cv.saving)return;
  it.shown=!it.shown;if(it.shown)wakeUp(it);
  cvEdited();repaintCv(`[data-cvtog="${path}"]`);
}
function cvMove(path,i,d){
  const a=cvAt(path),k=i+d;if(!a||S.cv.saving||k<0||k>=a.length)return;
  [a[i],a[k]]=[a[k],a[i]];
  cvEdited();repaintCv(`[data-cvmove="${path}"][data-i="${k}"][data-d="${d}"]`);
}
function cvText(el){
  const C=S.cv,v=C.view;
  if(el.dataset.cvtext){const b=cvAt(el.dataset.cvtext);if(!b)return;b.text=el.value;b.edited=true;el.classList.toggle("over",cpLen(el.value)>C.limits.bullet)}
  else if(el.id==="cvsum-all")v.summary.text=el.value;
  else{C.sum[el.id==="cvsum-pre"?"pre":"post"]=el.value;v.summary.text=C.sum.pre+C.sum.lock+C.sum.post}
  if(!el.dataset.cvtext){C.sumEdited=true;el.classList.toggle("over",cpLen(v.summary.text)>C.limits.summary)}
  cvEdited();
}
function cvAnswer(){   /* the view as the form's answer: what GET added and the master texts stay home */
  const {versions,...edits}=S.cv.view;
  return JSON.parse(JSON.stringify(edits,(k,val)=>k==="master_text"||k==="edited"?undefined:val));
}
/* Save and Back to version share this. The form is locked while the request runs; the fieldset is looked up again
   afterwards, because a re-render meanwhile (a star click, the Live/PDF switch) may have replaced it. */
async function cvSend(url,body,okMsg,failMsg){
  const C=S.cv,id=S.sel;
  C.saving=true;C.msg="";C.errors=[];C.warnings=[];C.fieldErrors=[];
  const locked=$("#cvfs");if(locked)locked.disabled=true;paintCvMeta();
  const r=await api(url,body);
  C.saving=false;
  if(S.sel!==id||S.cv!==C)return;
  if(r.ok){
    C.errors=r.data.errors||[];C.warnings=r.data.warnings||[];C.bad=false;C.msg=okMsg(r.data);
    if(r.data.view)useView(C,r.data.view);
    else{C.dirty=false;C.stale=true}   /* saved, but not read back: the form must be reloaded before the next edit */
    S.pdfV=Date.now();repaintCv();
    await refreshJob(true);
    if(S.cv===C)paintCvAfter();
    loadList();return;
  }
  C.bad=true;C.msg=r.data.error||failMsg;if(r.code===409)C.stale=true;
  C.fieldErrors=Array.isArray(r.data.errors)?r.data.errors:[];
  const fs=$("#cvfs");if(fs)fs.disabled=false;
  paintCvMeta();
}
async function saveCv(){
  const C=S.cv;if(!C||!C.dirty||C.saving)return;
  const over=cvOver();
  if(over){C.msg=`${over} field${over>1?"s are":" is"} over the limit (${C.limits.bullet} characters a bullet, ${C.limits.summary} for the summary).`;C.bad=true;paintCvMeta();return}
  await cvSend(`/api/jobs/${S.sel}/cv`,cvAnswer(),d=>(d.pdf?"Saved: the DOCX and the PDF are rebuilt.":"Saved: the DOCX is rebuilt (no PDF this time, see below).")
    +` The previous draft is version ${d.kept_version}. It reaches the vault within a minute.`,"Couldn't save.");
}
async function restoreCv(){
  const C=S.cv,sel=$("#cvver");if(!C||!sel||C.dirty||C.saving)return;
  const n=parseInt(sel.value,10);
  await cvSend(`/api/jobs/${S.sel}/cv/restore`,{n,revision:C.view.revision},
    d=>`Back to version ${n}. The draft you had is kept as version ${d.kept_version}.`,"Couldn't go back.");
}
function letterPane(j){
  const L=S.letter,open=j.actions.some(a=>a.action==="draft_cover_letter"&&(a.state==="queued"||a.state==="running"));
  if(open)return '<div class="file"><i class="dot"></i>Writing the cover letter…</div>';
  if(!L)return '<div class="muted">Loading…</div>';
  if(!L.exists)return `<div class="muted">No cover letter yet.</div><div class="acts"><button class="primary" data-act="queue" data-what="draft_cover_letter">Draft cover letter <span class="small">(about $0.05)</span></button></div>`;
  return `<textarea class="letter" id="ltext" aria-label="Cover letter">${esc(L.text)}</textarea>`
   +`<div class="acts"><button class="primary" id="lsave" data-act="lsave" ${L.dirty?"":"disabled"}>Save</button><span class="small muted" id="lwords">${L.words||0} words</span>`
   +`<span class="small" id="lmsg"></span><span style="margin-left:auto">${confirmBtn("letterredraft","Redraft","$0.05")}</span></div><ul class="chk" id="lchecks"></ul>`;
}
/* The letter's status line, word count, Save button and checks are repainted in place: the box itself is never rebuilt
   while it holds text, so a repaint can't lose the text or the caret. */
function paintLetterMeta(){
  const L=S.letter;if(!L||!$("#lsave"))return;
  $("#lsave").disabled=!L.dirty||S.saving;
  $("#lwords").textContent=(L.words||0)+" words";
  const m=$("#lmsg");m.textContent=L.msg||"";m.className="small "+(L.msgBad?"err":"muted");
  $("#lchecks").innerHTML=[...(L.errors||[]).map(e=>`<li class="e">${esc(e)}</li>`),...(L.warnings||[]).map(w=>`<li class="w">${esc(w)}</li>`)].join("");
}
function panesRow(){return `<div class="panes" role="tablist">${panesHtml(S.job)}</div>`}
function renderDetail(){
  const d=$("#detail"),j=S.job;
  if(S.sel==null){d.innerHTML='<div class="empty">Nothing selected.</div>';return}
  if(!j){d.innerHTML='<div class="empty">Loading…</div>';return}
  const sc=Math.min(7,Math.max(4,j.score));
  let body=S.pane==="cv"?cvPane(j):S.pane==="letter"?letterPane(j):jobPane(j);
  d.innerHTML=`<div class="head"><span class="score s${sc}" style="font-size:16px">${j.score}/10</span><div style="min-width:0"><h2>${esc(j.title)}</h2>`
   +`<div class="muted">${esc(j.company)} · ${esc(j.track)} · found ${esc(j.run_date)}${j.favorite?' · <span title="The scorer\'s favorite">⭐</span>':""}</div></div>`
   +`<button class="star${j.starred?" on":""}" data-star="${j.id}" aria-label="${j.starred?"Unstar":"Star"}">${j.starred?"★":"☆"}</button></div>`
   +panesRow()+body;
  const desc=$("#desc");if(desc)desc.textContent=j.description||"";
  const o=$("#othertext");if(o)o.focus();
  const ta=$("#ltext");if(ta&&S.letter)paintLetterMeta();
  if($("#cvform"))paintCvMeta();
}
function setPane(p){
  S.pane=p;S.confirm=null;S.letterTouched=false;S.cvTouched=false;writeHash();renderDetail();
  if(p==="letter")openLetter(true);
  if(p==="cv")openCv(false);
}
function applyLetter(d){
  const ta=$("#ltext");
  S.letter={...d,forJob:S.sel,dirty:false,msg:"",msgBad:false};
  if(ta&&d.exists){ta.value=d.text;paintLetterMeta()}else if(S.pane==="letter")renderDetail();
}
async function openLetter(force){
  if(S.letter&&S.letter.forJob===S.sel&&!force)return;
  if(letterDirty())return;   /* never replace text the owner typed */
  const id=S.sel,r=await api(`/api/jobs/${id}/letter`);
  if(S.sel!==id||letterDirty())return;
  applyLetter(r.data);
}

/* ---------- actions ---------- */
async function mark(label,reasons,text){
  const j=S.job;if(!j||j.label||S.marking)return;
  S.marking=true;
  try{
    const list=S.list.jobs,i=list.findIndex(x=>x.id===j.id);
    const next=S.tab==="review"?(list[i+1]||list[i-1]||{}).id:undefined;
    const r=await api(`/api/jobs/${j.id}/label`,{label,reasons:reasons||[],text:text||""});
    if(!r.ok){toast(r.data.error||"Couldn't save that.");return}
    if(!r.data.ok){toast(r.data.notice||"Already marked");await loadList();await refreshJob(true);return}
    S.otherOpen=false;
    const id=j.id,token=r.data.token;
    toast((label==="applied"?"Marked Applied: ":"Not interested: ")+j.title,()=>undoMark(id,token));
    await loadList();
    if(S.tab==="review"){
      if(next!=null)selectJob(next);
      else if(!dirty()){S.sel=null;S.job=null;writeHash();renderList();renderDetail()}
    }else await refreshJob(true);
  }finally{S.marking=false}
}
async function undoMark(id,token){
  const r=await api(`/api/jobs/${id}/undo`,{token});
  toast(r.ok&&r.data.ok?"Undone":(r.data.notice||r.data.error||"Nothing to undo"));
  if(!(r.ok&&r.data.ok))return;
  if(S.tab==="applied"||S.tab==="skipped")S.tab="review";
  await loadList();
  if(S.sel===id)await refreshJob(true);else selectJob(id);
}
async function refreshJob(quiet){const id=S.sel;if(id==null)return;S.jobP=loadJob(quiet);await S.jobP}
async function toggleStar(id){
  const cur=(S.job&&S.job.id===id)?S.job.starred:(S.list.jobs.find(x=>x.id===id)||{}).starred;
  const r=await api(`/api/jobs/${id}/star`,{starred:!cur});   /* the state asked for, never a blind flip */
  if(!r.ok){toast(r.data.error||"Couldn't star that.");return}
  if(S.job&&S.job.id===id){S.job.starred=r.data.starred;renderDetail()}
  await loadList();
}
async function queue(what){
  const id=S.sel,r=await api(`/api/jobs/${id}/queue`,{action:what});
  if(!r.ok){toast(r.data.error||"Couldn't queue that.");return}
  toast(r.data.queued?"Queued. It starts within a minute.":"Already queued.");
  await refreshJob(true);
}
async function redraft(kind){
  const id=S.sel,url=kind==="letter"?`/api/jobs/${id}/letter/redraft`:`/api/jobs/${id}/cv/redraft`;
  clearTimeout(S.confirmT);S.confirm=null;
  const r=await api(url,{confirm:true});
  if(!r.ok){toast(r.data.error||"Couldn't redraft.");paintConfirm();return}
  toast("The old one is kept in .versions. A new one is queued.");
  S.letter=null;S.cv=null;await refreshJob();
}
async function saveLetter(){
  const L=S.letter;if(!L||!L.dirty||S.saving)return;
  const sent=L.text;S.saving=true;paintLetterMeta();
  const r=await api(`/api/jobs/${S.sel}/letter`,{text:sent,sha:L.sha});
  S.saving=false;
  if(r.ok){
    Object.assign(L,{sha:r.data.sha,errors:r.data.errors,warnings:r.data.warnings,words:r.data.words,msgBad:false});
    L.dirty=L.text!==sent;   /* typed while the save was in flight: still unsaved */
    L.msg=L.dirty?"Saved up to where you stopped typing. The rest isn't saved yet.":"Saved. It reaches the vault within a minute.";
  }else{L.msg=r.data.error||"Couldn't save.";L.msgBad=true}
  paintLetterMeta();
}
function armConfirm(key){
  S.confirm=key;S.confirmAt=Date.now()+600;paintConfirm();
  setTimeout(paintConfirm,650);
  clearTimeout(S.confirmT);S.confirmT=setTimeout(()=>{S.confirm=null;paintConfirm()},8000);
}

/* ---------- live status ---------- */
function stopPoll(){if(S.poll){clearInterval(S.poll);S.poll=null}}
function startPoll(){if(!S.poll)S.poll=setInterval(tick,3000)}
async function reloadLetterQuiet(){
  if(letterDirty())return;
  const id=S.sel,r=await api(`/api/jobs/${id}/letter`);
  if(S.sel!==id||letterDirty())return;
  applyLetter(r.data);
}
async function tick(){
  const id=S.sel;if(id==null){stopPoll();return}
  const r=await api(`/api/jobs/${id}/status`);
  if(!r.ok||S.sel!==id)return;
  const now=new Set(r.data.actions.filter(a=>a.state==="queued"||a.state==="running").map(a=>a.id));
  r.data.actions.filter(a=>S.open.has(a.id)&&!now.has(a.id)).forEach(a=>
    toast(a.state==="failed"?`${a.label} failed: ${a.error||"no reason recorded"}`:`${a.label}: done`));
  S.open=now;
  if(!r.data.busy){
    stopPoll();S.pdfV=Date.now();
    await refreshJob(true);
    if(S.pane==="letter")reloadLetterQuiet();
    loadList();
  }
}

/* ---------- events ---------- */
function goTab(t){
  S.tab=t;S.job=null;S.sel=null;S.letter=null;S.cv=null;writeHash();
  loadList().then(()=>{const f=S.list.jobs[0];if(f)selectJob(f.id);else{renderList();renderDetail()}});
}
document.addEventListener("click",e=>{
  const star=e.target.closest("[data-star]");
  if(star){e.stopPropagation();toggleStar(+star.dataset.star);return}
  const cvt=e.target.closest("[data-cvtog]");if(cvt&&S.cv){cvToggle(cvt.dataset.cvtog);return}
  const cvm=e.target.closest("[data-cvmove]");if(cvm&&S.cv){cvMove(cvm.dataset.cvmove,+cvm.dataset.i,+cvm.dataset.d);return}
  const b=e.target.closest("button,[data-sel]");if(!b)return;
  if(b.dataset.tab){const t=b.dataset.tab;if(dirty())askLeave(()=>{S.letter=null;S.cv=null;goTab(t)});else goTab(t);return}
  if(b.dataset.sel&&!b.dataset.act){selectJob(+b.dataset.sel);return}
  if(b.dataset.pane){setPane(b.dataset.pane);return}
  if(b.dataset.reason){b.dataset.reason==="other"?(S.otherOpen=true,renderDetail()):mark("skipped",[b.dataset.reason]);return}
  switch(b.dataset.act){
    case"applied":mark("applied");break;
    case"undo":if(S.job&&S.job.token!=null)undoMark(S.job.id,S.job.token);break;
    case"toastundo":{const u=S.undo;$("#toast").hidden=true;S.undo=null;if(u)u();break}
    case"queue":queue(b.dataset.what);break;
    case"othersave":mark("skipped",["other"],($("#othertext")||{}).value);break;
    case"othercancel":S.otherOpen=false;renderDetail();break;
    case"lsave":saveLetter();break;
    case"letterredraft":armConfirm("letterredraft");break;
    case"cvredraft":armConfirm("cvredraft");break;
    case"letterredraftgo":if(Date.now()>=S.confirmAt)redraft("letter");break;
    case"cvredraftgo":if(Date.now()>=S.confirmAt)redraft("cv");break;
    case"cancelconfirm":clearTimeout(S.confirmT);S.confirm=null;paintConfirm();break;
    case"cvsave":saveCv();break;
    case"cvrestore":restoreCv();break;
    case"cvreload":if(S.cv){S.cv.dirty=false;S.cv.msg="";openCv(true)}break;
    case"cvshow":S.cvPdf=b.dataset.what==="pdf";renderDetail();break;
    case"keepediting":{$("#leave").hidden=true;S.leave=null;const ta=$("#ltext")||$("#cvform textarea");if(ta)ta.focus();break}
    case"cvretry":S.cv=null;renderDetail();openCv(true);break;
    case"discard":{const go=S.leave;$("#leave").hidden=true;S.leave=null;if(S.letter)S.letter.dirty=false;if(S.cv)S.cv.dirty=false;if(go)go();break}
  }
});
document.addEventListener("input",e=>{
  if(e.target.id==="ltext"&&S.letter){
    S.letter.text=e.target.value;S.letter.dirty=true;S.letter.msg="";S.letter.words=(e.target.value.match(/\S+/g)||[]).length;
    paintLetterMeta();
  }
  else if(S.cv&&S.cv.view&&(e.target.dataset.cvtext||/^cvsum-/.test(e.target.id)))cvText(e.target);
});
document.addEventListener("change",e=>{if(e.target.id==="cvver"){const b=$("#cvrestore");if(b)b.textContent="Back to version "+e.target.value}});
document.addEventListener("focusin",e=>{if(e.target.id==="ltext")S.letterTouched=true;if(e.target.closest&&e.target.closest("#cvform"))S.cvTouched=true});
window.addEventListener("beforeunload",e=>{if(dirty()){e.preventDefault();e.returnValue=""}});
$("#q").addEventListener("input",e=>{clearTimeout(S.qT);S.qT=setTimeout(()=>{S.q=e.target.value.trim();loadList()},150)});
function move(d){
  const l=S.list.jobs,i=l.findIndex(j=>j.id===S.sel),n=l[Math.max(0,Math.min(l.length-1,i+d))];
  if(n)selectJob(n.id);
}
/* Shortcut keys: judged at key-press time from the element that has focus right now. They never fire while focus is in
   an editable field, nor while the cover letter is open after its box was last used (focus may have left it). */
document.addEventListener("keydown",e=>{
  const t=document.activeElement,typing=t&&(t.tagName==="INPUT"||t.tagName==="TEXTAREA"||t.tagName==="SELECT"||t.isContentEditable);
  if(typing){
    if(e.key==="Enter"&&t.id==="othertext"){e.preventDefault();mark("skipped",["other"],t.value)}
    else if(e.key==="Escape"){t.blur();if(t.id==="othertext"){S.otherOpen=false;renderDetail()}}
    return;
  }
  if(e.ctrlKey||e.metaKey||e.altKey||e.isComposing)return;
  if(S.pane==="letter"&&S.letterTouched)return;
  if(S.pane==="cv"&&S.cvTouched)return;   /* the CV form's buttons and boxes keep their keys */
  const k=e.key;
  if(k==="/"){e.preventDefault();$("#q").focus();return}
  if(k==="Escape"){if(S.otherOpen){S.otherOpen=false;renderDetail()}return}
  if(k==="j"||k==="ArrowDown"){e.preventDefault();move(1)}
  else if(k==="k"||k==="ArrowUp"){e.preventDefault();move(-1)}
  else if(k==="u"){const j=S.job;if(S.undo){const u=S.undo;$("#toast").hidden=true;S.undo=null;u()}else if(j&&j.label&&j.token!=null)undoMark(j.id,j.token)}
  else if(/^[adp1-8]$/.test(k)){const id=S.sel;ready().then(()=>jobKey(k,id))}   /* waits for the job to load, acts on the job the key was pressed on */
});
function jobKey(k,id){
  const j=S.job;if(!j||j.id!==id)return;
  if(k==="a")mark("applied");
  else if(/^[1-8]$/.test(k)){const c=REASONS[+k-1][0];if(c==="other"){S.pane="job";S.otherOpen=true;renderDetail()}else mark("skipped",[c])}
  else if(k==="d"&&!j.cv.docx&&j.cv.state!=="done")queue("draft_cv");
  else if(k==="p"&&j.cv.docx&&!j.cv.pdf)queue("make_pdf");
}
function applyHash(){readHash();loadList().then(()=>{S.job=null;S.cv=null;S.jobP=S.sel!=null?loadJob():null;renderDetail()})}
window.addEventListener("hashchange",()=>{
  if(dirty()){const target=location.hash;writeHash();askLeave(()=>{S.letter=null;S.cv=null;history.replaceState(null,"",target);applyHash()});return}
  applyHash();
});
(async function init(){
  readHash();
  await loadList();
  if(S.sel==null&&S.list.jobs.length){S.sel=S.list.jobs[0].id;writeHash()}
  renderList();renderDetail();
  if(S.sel!=null){S.jobP=loadJob();await S.jobP}
  if(S.job&&S.job.label&&S.tab==="review"){S.tab=S.job.label;writeHash();await loadList()}
})();
</script>
</html>
"""

PAGE = _HTML.encode("utf-8")
