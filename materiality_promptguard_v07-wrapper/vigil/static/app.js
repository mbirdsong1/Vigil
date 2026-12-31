let previewToken = null, previewFilename = null, previewHeaders = [];
const fmt = n => new Intl.NumberFormat('en-US',{maximumFractionDigits:0}).format(Number(n||0));
const money = n => new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',maximumFractionDigits:0}).format(Number(n||0));
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));


const $ = id => document.getElementById(id);
async function api(url, options){
  const r=await fetch(url,options); let d={};
  try{d=await r.json();}catch(e){}
  if(!r.ok) throw new Error(typeof d.detail==='string'?d.detail:`Request failed (${r.status})`);
  return d;
}
const sendJson=(url,body,method='POST')=>api(url,{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
const pill=(value,score)=>value?`<span class="pill ${value==='block'?'bad':value==='flag'?'warn':'good'}">${esc(value)}${score==null?'':' · '+esc(score)}</span>`:'—';
const STATUS={completed:'Completed',blocked_input:'Prompt rejected',blocked_output:'Reply withheld',scan_only:'Scanned only',provider_error:'Model error'};

function showView(id){
  if(!$(id)?.classList.contains('view')) id='chat';
  document.querySelectorAll('.view').forEach(v=>v.classList.toggle('active-view',v.id===id));
  document.querySelectorAll('.nav').forEach(a=>a.classList.toggle('active',a.dataset.view===id));
  document.body.classList.remove('menu-open');
  if(location.hash!=='#'+id) history.replaceState(null,'','#'+id);
  if(id==='connection') loadProviders(); if(id==='overview') refreshOverview(); if(id==='policies') loadPolicies();
  if(id==='audit') loadAudit(); if(id==='imports') loadDecisions(); if(id==='logs') loadLogs();
}
document.querySelectorAll('[data-view]').forEach(a=>a.addEventListener('click',e=>{e.preventDefault();showView(a.dataset.view);}));
window.addEventListener('hashchange',()=>showView(location.hash.slice(1)));

/* Models */
let providers=[];
function selectedModel(){const v=$('model-picker').value,i=v.indexOf('|');return i<0?['','']:[v.slice(0,i),v.slice(i+1)];}
function readSaved(){try{return localStorage.getItem('vigil-model')||'';}catch(e){return '';}}
function fillPickers(){
  const groups=providers.filter(p=>p.models.length).map(p=>`<optgroup label="${esc(p.label)}">${p.models.map(m=>`<option value="${esc(p.id+'|'+m)}">${esc(m)}</option>`).join('')}</optgroup>`).join('');
  for(const [id,empty] of [['model-picker','Connect a model'],['scan-model','Local rules only (no model)']]){
    const select=$(id),previous=select.value||(id==='model-picker'?readSaved():$('model-picker').value);
    select.innerHTML=id==='scan-model'?`<option value="">${empty}</option>${groups}`:(groups||`<option value="">${empty}</option>`);
    if([...select.options].some(o=>o.value===previous)) select.value=previous;
  }
  showReader();
}
function showReader(){$('policy-reader-name').textContent=selectedModel()[1]||'No model selected';}
$('model-picker').addEventListener('change',()=>{try{localStorage.setItem('vigil-model',$('model-picker').value);}catch(e){}$('scan-model').value=$('model-picker').value;showReader();});
function renderProviders(){
  // Don't rebuild the form while someone is typing a key into it.
  if($('provider-list').contains(document.activeElement)&&document.activeElement.tagName==='INPUT') return;
  $('provider-list').innerHTML=providers.map(p=>{
    const ok=p.models.length>0;
    const state=ok?`Connected · ${p.models.length} model${p.models.length>1?'s':''}`:esc(p.error||'No models loaded yet.');
    const field=(p.base_url?`<label>Server address<input name="base_url" value="${esc(p.base_url)}" spellcheck="false"></label>`:'')
      +(p.local?'':`<label>API key<input name="api_key" type="password" autocomplete="off" placeholder="${p.has_key?'Saved, ends in '+esc(p.key_hint.slice(1)):'Paste your key'}"></label>`);
    return `<form class="panel provider" data-provider="${p.id}"><h2><i class="dot ${ok?'ok':''}"></i>${esc(p.label)}</h2><p class="muted">${state}</p>${field}<div class="row"><button class="small-button" type="submit">Save</button>${!p.local&&p.has_key?'<button class="text-button" type="button" data-remove>Remove key</button>':''}</div></form>`;
  }).join('');
}
async function loadProviders(){
  try{providers=await api('/api/providers',{cache:'no-store'});fillPickers();renderProviders();}
  catch(e){$('provider-list').innerHTML=`<div class="empty">Could not check connections: ${esc(e.message)}</div>`;}
}
async function saveProvider(id,body){
  try{await sendJson(`/api/providers/${id}`,body,'PUT');document.activeElement.blur();await loadProviders();}
  catch(e){$('chat-status').textContent=e.message;alert(e.message);}
}
$('provider-list').addEventListener('submit',e=>{e.preventDefault();const data=Object.fromEntries(new FormData(e.target).entries());if(data.api_key==='')delete data.api_key;saveProvider(e.target.dataset.provider,data);});
$('provider-list').addEventListener('click',e=>{if(e.target.matches('[data-remove]'))saveProvider(e.target.closest('form').dataset.provider,{api_key:''});});
$('refresh-models').addEventListener('click',loadProviders);

async function readAttachment(file){
  if(!file) return {attachment_name:'',attachment_text:''};
  const fd=new FormData();fd.append('file',file);
  const d=await api('/api/gateway/attachments/extract',{method:'POST',body:fd});
  return {attachment_name:file.name,attachment_text:d.text};
}

/* Chat */
let conversationId=null, conversationList=[], sending=false, pollTimer=null;
function markdown(text){
  // Escape first, then add a few tags, so model output can never inject HTML.
  return esc(text).split(/```/).map((part,i)=>{
    if(i%2) return `<pre><code>${part.replace(/^[\w+-]*\n/,'')}</code></pre>`;
    return part.split(/\n{2,}/).filter(b=>b.trim()).map(block=>{
      block=block.replace(/`([^`\n]+)`/g,'<code>$1</code>').replace(/\*\*([^*\n]+)\*\*/g,'<strong>$1</strong>').replace(/^#{1,6} (.+)$/gm,'<strong>$1</strong>');
      return `<p>${block.replace(/\n/g,'<br>')}</p>`;
    }).join('');
  }).join('');
}
function bubble(m){
  if(m.role==='user'){
    const flag=m.scan_decision==='flag'?`<small class="tagline warn-text">Flagged by the scanner · score ${esc(m.scan_score)}</small>`:'';
    return `<div class="msg user"><div>${m.attachment?`<small class="tagline">📎 ${esc(m.attachment)}</small>`:''}${esc(m.display)}</div>${flag}</div>`;
  }
  if(m.status&&m.status!=='completed'){
    return `<div class="msg notice"><b>${esc(STATUS[m.status]||'Not completed')}</b><p>${esc(m.content)}</p>${m.status==='provider_error'?'':'<a href="#logs">View in scan results &amp; logs</a>'}</div>`;
  }
  let note='';
  if(m.decision_status==='pending') note='Checking this reply for decisions…';
  if(m.decision_status==='recorded') note=`<a href="#imports">${esc(m.decision_note)} View decisions</a>`;
  if(m.decision_status==='failed') note=`<span class="warn-text">${esc(m.decision_note)}</span>`;
  return `<div class="msg ai">${markdown(m.content)}<small class="tagline">${esc(m.model)}${note?' — '+note:''}</small></div>`;
}
function renderThread(messages,scroll=true){
  $('welcome').hidden=messages.length>0;
  $('messages').innerHTML=messages.map(bubble).join('');
  $('chat').classList.toggle('has-messages',messages.length>0);
  if(scroll) $('thread').scrollTop=$('thread').scrollHeight;
}
async function refreshThread(scroll=true,tries=0){
  clearTimeout(pollTimer); const id=conversationId; if(!id) return;
  const d=await api(`/api/conversations/${id}`); if(id!==conversationId) return;
  renderThread(d.messages,scroll);
  if(tries<150&&d.messages.some(m=>m.role==='assistant'&&m.decision_status==='pending')) pollTimer=setTimeout(()=>refreshThread(false,tries+1).catch(()=>{}),2000);
}
async function send(){
  const input=$('chat-input'),file=$('chat-file').files[0],text=input.value.trim(),[provider,model]=selectedModel(),status=$('chat-status');
  if(sending||(!text&&!file)) return;
  const isCommand=/^\s*(approve|deny|show pending)\b/i.test(text);
  if(!model&&!isCommand){status.innerHTML='Connect a model first on the <a href="#connection">Models page</a>.';return;}
  sending=true;$('send').disabled=true;status.textContent=file?'Reading your file…':'';
  const startedIn=conversationId;
  try{
    const attachment=await readAttachment(file);
    $('welcome').hidden=true;$('chat').classList.add('has-messages');
    $('messages').insertAdjacentHTML('beforeend',bubble({role:'user',display:text,attachment:file?.name})+'<div class="msg ai typing">Working on it…</div>');
    $('thread').scrollTop=$('thread').scrollHeight;status.textContent='';
    input.value='';grow();clearFile();
    const d=await sendJson('/api/chat',{provider,model:model||'erp',text,conversation_id:startedIn,...attachment});
    // If the person opened another chat while waiting, leave that one on screen.
    if(conversationId===startedIn){conversationId=d.conversation_id;await refreshThread();if(d.scan.degraded)status.textContent='The AI classifier was unavailable for this prompt, so only the local rules checked it.';}
    await loadHistory();
  }catch(e){
    status.textContent=e.message;input.value=text;grow();
    document.querySelector('.typing')?.previousElementSibling?.remove();document.querySelector('.typing')?.remove();
  }finally{sending=false;$('send').disabled=false;}
}
function grow(){const t=$('chat-input');t.style.height='auto';t.style.height=Math.min(t.scrollHeight,180)+'px';}
function clearFile(){$('chat-file').value='';$('chat-file-chip').hidden=true;}
$('chat-input').addEventListener('input',grow);
$('chat-input').addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();send();}});
$('send').addEventListener('click',send);
$('chat-file').addEventListener('change',()=>{const f=$('chat-file').files[0];$('chat-file-chip').hidden=!f;if(f)$('chat-file-chip').querySelector('span').textContent=f.name;});
$('chat-file-chip').querySelector('button').addEventListener('click',clearFile);
document.querySelectorAll('.suggestions button').forEach(b=>b.addEventListener('click',()=>{$('chat-input').value=b.textContent;grow();$('chat-input').focus();}));
function newChat(){conversationId=null;clearTimeout(pollTimer);renderThread([]);$('chat-status').textContent='';showView('chat');renderHistory();$('chat-input').focus();}
$('new-chat').addEventListener('click',newChat);

/* Chat history in the sidebar */
function groupName(c){
  if(c.pinned) return 'Pinned';
  const day=d=>new Date(d.getFullYear(),d.getMonth(),d.getDate()),age=Math.round((day(new Date())-day(new Date(c.updated_at)))/864e5);
  return age<=0?'Today':age===1?'Yesterday':age<=7?'Previous 7 days':'Older';
}
function renderHistory(){
  const q=$('chat-search').value.trim().toLowerCase(),groups={};
  conversationList.filter(c=>c.title.toLowerCase().includes(q)).forEach(c=>(groups[groupName(c)]||=[]).push(c));
  $('history').innerHTML=['Pinned','Today','Yesterday','Previous 7 days','Older'].filter(g=>groups[g]).map(g=>`<details open><summary>${g}</summary>${groups[g].map(c=>`<div class="hist ${c.id===conversationId?'active':''}" data-id="${esc(c.id)}"><button type="button" class="open">${esc(c.title)}</button><button type="button" class="act pin" aria-label="${c.pinned?'Unpin':'Pin'} chat" title="${c.pinned?'Unpin':'Pin'}">${c.pinned?'★':'☆'}</button><button type="button" class="act del" aria-label="Delete chat" title="Delete">×</button></div>`).join('')}</details>`).join('');
}
async function loadHistory(){try{conversationList=await api('/api/conversations');renderHistory();}catch(e){}}
$('history').addEventListener('click',async e=>{
  const row=e.target.closest('.hist');if(!row)return;const id=row.dataset.id;
  if(e.target.matches('.open')){conversationId=id;showView('chat');renderHistory();await refreshThread();}
  if(e.target.matches('.pin')){await api(`/api/conversations/${id}/pin`,{method:'POST'});await loadHistory();}
  if(e.target.matches('.del')){
    if(!confirm('Delete this chat? Its scan logs and recorded decisions are kept.'))return;
    await api(`/api/conversations/${id}`,{method:'DELETE'});if(id===conversationId)newChat();await loadHistory();
  }
});
$('search-btn').addEventListener('click',()=>{document.body.classList.remove('collapsed');const s=$('chat-search');s.hidden=!s.hidden;if(!s.hidden)s.focus();else{s.value='';renderHistory();}});
$('chat-search').addEventListener('input',renderHistory);
$('collapse-btn').addEventListener('click',()=>{if(matchMedia('(max-width:760px)').matches)document.body.classList.remove('menu-open');else document.body.classList.toggle('collapsed');});
$('menu-btn').addEventListener('click',()=>document.body.classList.add('menu-open'));

/* Scan-only page */
$('scan-file').addEventListener('change',()=>$('scan-file-name').textContent=$('scan-file').files[0]?.name||'TXT, PDF, Word, Markdown, CSV or JSON');
$('scan-run').addEventListener('click',async()=>{
  const text=$('scan-text').value.trim(),file=$('scan-file').files[0],msg=$('scan-status'),out=$('scan-result'),button=$('scan-run');
  if(!text&&!file){msg.textContent='Enter a prompt or upload a file.';return;}
  const v=$('scan-model').value,i=v.indexOf('|');
  button.disabled=true;out.hidden=true;msg.textContent='Scanning…';
  try{
    const d=await sendJson('/api/scan',{text,provider:i<0?'':v.slice(0,i),model:i<0?'':v.slice(i+1),...await readAttachment(file)});
    const verdict={allow:'Allowed',flag:'Flagged for review',block:'Rejected'}[d.decision];
    out.hidden=false;out.className='verdict '+d.decision;
    out.innerHTML=`<h3>${verdict} · risk score ${esc(d.score)}</h3><p>${esc(d.categories.join(', ').replace(/_/g,' ')||'No risk categories matched.')}</p>${d.reason?`<p>${esc(d.reason)}</p>`:''}${d.degraded?`<p class="warn-text">${esc(d.explanation.ai.reason)}</p>`:''}<details><summary>Full evidence</summary><pre class="code-sample"><code>${esc(JSON.stringify(d.explanation,null,2))}</code></pre></details>`;
    msg.textContent='Saved to Scan results & logs.';
  }catch(e){msg.textContent='Error: '+e.message;}finally{button.disabled=false;}
});

/* Logs */
let logFilter='all';
async function loadLogs(){
  const rows=$('log-rows');
  try{
    const {items}=await api(`/api/gateway/events?limit=200&show=${logFilter}`);
    const capture={recorded:'Recorded',none:'None found',failed:'Failed',pending:'Checking…',no_policies:'No policies'};
    rows.innerHTML=items.length?items.map(x=>`<tr><td>${esc(new Date(x.created_at).toLocaleString())}</td><td>${esc(x.provider)} / ${esc(x.model)}</td><td>${pill(x.prompt_decision,x.prompt_score)}</td><td>${pill(x.output_decision,x.output_score)}</td><td>${esc(STATUS[x.status]||x.status)}</td><td>${esc(capture[x.decision_status]||'—')}</td><td><button class="text-button" data-log="${x.id}">Inspect</button></td></tr>`).join(''):`<tr><td colspan="7" class="empty">${logFilter==='all'?'Nothing scanned yet. Send a prompt from Chat.':'No '+logFilter+' prompts.'}</td></tr>`;
  }catch(e){rows.innerHTML=`<tr><td colspan="7">${esc(e.message)}</td></tr>`;}
}
$('log-rows').addEventListener('click',async e=>{
  const id=e.target.dataset.log;if(!id)return;const box=$('log-detail');
  try{
    const x=await api(`/api/gateway/interactions/${id}`),block=(title,value)=>`<h3>${title}</h3><pre class="code-sample"><code>${esc(value)}</code></pre>`;
    box.className='';box.innerHTML=`<p><b>${esc(STATUS[x.status]||x.status)}</b> · ${esc(x.provider)} / ${esc(x.model)} · trace ${esc(x.trace_id)}</p>${x.decision_note?`<p class="muted">${esc(x.decision_note)}</p>`:''}${block('Prompt',x.prompt_text)}${block('Response',x.response_text||'No response.')}${x.tool_calls.length?block('Tool calls',JSON.stringify(x.tool_calls,null,2)):''}${block('Prompt scan',JSON.stringify(x.promptguard_explanation,null,2))}${block('Output scan',JSON.stringify(x.output_explanation,null,2))}`;
    box.scrollIntoView({behavior:'smooth',block:'nearest'});
  }catch(err){box.textContent=err.message;}
});
$('log-filters').addEventListener('click',e=>{if(!e.target.dataset.show)return;logFilter=e.target.dataset.show;$('log-filters').querySelectorAll('button').forEach(b=>b.classList.toggle('on',b===e.target));loadLogs();});
$('refresh-logs').addEventListener('click',loadLogs);

/* Recorded decisions */
async function loadDecisions(){
  try{const items=await api('/api/decisions');
    $('decision-rows').innerHTML=items.length?items.map(x=>`<tr><td>${esc(x.decision_id)}</td><td>${esc(x.agent_name)}</td><td>${esc(x.action)}</td><td>${money(x.amount)}</td><td class="explanation">${esc(x.reasoning)}</td><td>${!x.checks?'Not checked':x.violations?`<span class="pill bad">${x.violations} violation${x.violations>1?'s':''}</span>`:'<span class="pill good">Compliant</span>'}</td></tr>`).join(''):'<tr><td colspan="6" class="empty">No decisions yet. Add a policy, then ask a model about a case it covers.</td></tr>';
  }catch(e){console.error(e);}
}
$('refresh-decisions').addEventListener('click',loadDecisions);
async function loadPolicies(){
  const box=document.getElementById('policy-list');
  try{const policies=await fetch('/api/policies').then(r=>r.json());document.getElementById('ov-policies').textContent=policies.filter(p=>p.active).length;
    box.innerHTML=policies.length?policies.map(p=>`<div class="policy-item"><div class="policy-top"><b>${esc(p.name)}</b><span class="pill ${p.active?'good':'neutral'}">${p.active?'Active':'Inactive'}</span></div><p>${esc(p.description||'No description supplied.')}</p><small>${p.when_text?`IF <b>${esc(p.when_text)}</b> THEN`:'ALWAYS'} <b>${esc(p.then_text)}</b> · ${esc(p.severity)} · v${p.version}</small><button class="text-button" data-toggle-policy="${p.id}">${p.active?'Deactivate':'Activate'}</button></div>`).join(''):'<div class="empty">No policies created yet. Create your first rule using the form.</div>';
    box.querySelectorAll('[data-toggle-policy]').forEach(b=>b.addEventListener('click',async()=>{await fetch(`/api/policies/${b.dataset.togglePolicy}/toggle`,{method:'POST'});loadPolicies();}));
  }catch(e){box.textContent='Could not load policies: '+e.message;}
}
document.getElementById('refresh-policies').addEventListener('click',loadPolicies);
const policyForm=document.getElementById('policy-form');
const OPS=[['equals','is'],['not_equals','is not'],['gt','greater than'],['gte','at least'],['lt','less than'],['lte','at most'],['is_true','is true'],['is_false','is false'],['not_empty','is filled in'],['is_empty','is empty'],['same_as','equals field'],['differs_from','differs from field'],['duplicate','repeats, with same fields'],['total_over','7-day total over (field = group)']];
const NO_VALUE=['is_true','is_false','not_empty','is_empty'];
function syncModes(){policyForm.querySelectorAll('[data-mode]').forEach(s=>s.closest('label').hidden=policyForm.querySelector(`[data-part="${s.dataset.mode}"]`).children.length<2);}
function addCondition(part,operator){
  const row=document.createElement('div');row.className='condition';
  row.innerHTML=`<input class="c-field" list="field-names" placeholder="field" aria-label="Field" required><select class="c-op" aria-label="Operator">${OPS.map(([v,l])=>`<option value="${v}">${l}</option>`).join('')}</select><input class="c-value" placeholder="value" aria-label="Value"><button type="button" class="icon-btn" aria-label="Remove condition">×</button>`;
  const op=row.querySelector('.c-op'),value=row.querySelector('.c-value');
  const sync=()=>{const none=NO_VALUE.includes(op.value);value.style.visibility=none?'hidden':'';value.required=!none;};
  op.value=operator;op.addEventListener('change',sync);sync();
  row.querySelector('button').addEventListener('click',()=>{row.remove();syncModes();});
  policyForm.querySelector(`[data-part="${part}"]`).append(row);syncModes();
}
function resetPolicyForm(){policyForm.reset();policyForm.querySelectorAll('[data-part]').forEach(p=>p.replaceChildren());addCondition('when','gt');addCondition('then','is_true');}
policyForm.querySelectorAll('[data-add]').forEach(b=>b.addEventListener('click',()=>addCondition(b.dataset.add,'equals')));
policyForm.addEventListener('submit',async e=>{
  e.preventDefault();const msg=document.getElementById('policy-message'),data=Object.fromEntries(new FormData(policyForm));
  data.rules={};
  for(const part of ['when','then']){
    data.rules[part]=[...policyForm.querySelectorAll(`[data-part="${part}"] .condition`)].map(r=>({field:r.querySelector('.c-field').value,operator:r.querySelector('.c-op').value,value:r.querySelector('.c-value').value}));
    data.rules[part+'_mode']=policyForm.querySelector(`[data-mode="${part}"]`).value;
  }
  data.rules.scope={team:data.s_team,agent_name:data.s_agent_name,decision_type:data.s_decision_type};data.rules.action=data.action;data.rules.test=!!data.test;
  try{const r=await fetch('/api/policies',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});const d=await r.json();if(!r.ok)throw new Error(d.detail||'Could not save policy');msg.textContent=d.message;resetPolicyForm();await loadPolicies();await refreshOverview();}catch(err){msg.textContent='Error: '+err.message;}
});
resetPolicyForm();

const fileInput=document.getElementById('decision-file');
fileInput.addEventListener('change',()=>document.getElementById('file-name').textContent=fileInput.files[0]?.name||'No file selected');
document.getElementById('upload-form').addEventListener('submit',async e=>{
  e.preventDefault();const file=fileInput.files[0];if(!file)return;const msg=document.getElementById('import-message');msg.textContent='Reading file…';
  try{const fd=new FormData();fd.append('file',file);const r=await fetch('/api/import/preview',{method:'POST',body:fd});const d=await r.json();if(!r.ok)throw new Error(d.detail||'Preview failed');previewToken=d.token;previewFilename=d.filename;previewHeaders=d.headers;renderMapping(d);msg.textContent=`Found ${fmt(d.row_count)} decision rows.`;}catch(err){msg.textContent='Error: '+err.message;}
});
function renderMapping(d){
  const panel=document.getElementById('mapping-panel');panel.hidden=false;document.getElementById('preview-summary').textContent=`${d.filename} · ${fmt(d.row_count)} rows · ${d.headers.length} source columns`;
  const suggestions={decision_id:['decision_id','id','request_id'],agent_name:['agent_name','agent','bot','model_name'],timestamp:['timestamp','created_at','date'],decision_type:['decision_type','type','task'],action:['action','decision','status','result'],amount:['amount','total','value','refund_amount'],currency:['currency'],reasoning:['reasoning','explanation','rationale','reason'],manager_approval:['manager_approval','approved_by_manager','manager_approved'],transaction_record:['transaction_record','receipt','has_receipt','record_present']};
  const fields=d.standard_fields;document.getElementById('mapping-fields').innerHTML=fields.map(field=>{const match=d.headers.find(h=>suggestions[field]?.includes(h.toLowerCase()))||'';return `<label>${esc(field)}${['decision_id','agent_name','action','amount'].includes(field)?' *':''}<select data-map-field="${field}"><option value="">— Do not map —</option>${d.headers.map(h=>`<option value="${esc(h)}" ${h===match?'selected':''}>${esc(h)}</option>`).join('')}</select></label>`}).join('');
  const sample=d.sample||[];document.getElementById('preview-table').innerHTML=sample.length?`<b>Source preview</b><div class="table-wrap"><table><thead><tr>${d.headers.slice(0,8).map(h=>`<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${sample.map(row=>`<tr>${d.headers.slice(0,8).map(h=>`<td>${esc(row[h])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`:'';
  panel.scrollIntoView({behavior:'smooth',block:'start'});
}
document.getElementById('commit-import').addEventListener('click',async()=>{
  if(!previewToken)return;const button=document.getElementById('commit-import'),msg=document.getElementById('commit-message');button.disabled=true;msg.textContent='Importing and evaluating…';
  try{const mapping={};document.querySelectorAll('[data-map-field]').forEach(s=>mapping[s.dataset.mapField]=s.value);const fd=new FormData();fd.append('token',previewToken);fd.append('filename',previewFilename);fd.append('mapping',JSON.stringify(mapping));const r=await fetch('/api/import/commit',{method:'POST',body:fd});const d=await r.json();if(!r.ok)throw new Error(d.detail||'Import failed');msg.textContent=d.message;previewToken=null;document.getElementById('mapping-panel').hidden=true;document.getElementById('upload-form').reset();document.getElementById('file-name').textContent='No file selected';await refreshOverview();await loadDecisions();}catch(err){msg.textContent='Error: '+err.message;}finally{button.disabled=false;}
});

async function loadAudit(){
  try{const d=await fetch('/api/audit').then(r=>r.json());document.getElementById('audit-decisions').textContent=fmt(d.decision_count);document.getElementById('audit-violations').textContent=fmt(d.violation_count);document.getElementById('audit-exposure').textContent=money(d.exposure);document.getElementById('ov-decisions').textContent=fmt(d.decision_count);document.getElementById('ov-violations').textContent=fmt(d.violation_count);document.getElementById('ov-exposure').textContent=money(d.exposure);
    const rows=document.getElementById('audit-rows');rows.innerHTML=d.rows.length?d.rows.map(x=>`<tr><td>${esc(x.decision_id)}</td><td>${esc(x.agent_name)}</td><td>${esc(x.action)}</td><td>${money(x.amount)}</td><td>${esc(x.policy_name)} <small>v${x.policy_version}</small></td><td><span class="pill ${x.result==='Violation'?'bad':'good'}">${esc(x.result)}</span></td><td class="explanation">${esc(x.explanation)}</td><td><select class="review-select" data-review-status="${x.evaluation_id}"><option ${x.review_status==='Unreviewed'?'selected':''}>Unreviewed</option><option ${x.review_status==='Confirmed violation'?'selected':''}>Confirmed violation</option><option ${x.review_status==='Not a violation'?'selected':''}>Not a violation</option><option ${x.review_status==='Needs investigation'?'selected':''}>Needs investigation</option></select><input class="review-note" data-review-note="${x.evaluation_id}" placeholder="Auditor note" value="${esc(x.review_note||'')}"><button class="text-button" data-save-review="${x.evaluation_id}">Save review</button></td></tr>`).join(''):'<tr><td colspan="8" class="empty">No evaluations yet. Import decisions and create policies.</td></tr>';
    rows.querySelectorAll('[data-save-review]').forEach(b=>b.addEventListener('click',async()=>{const id=b.dataset.saveReview;const status=rows.querySelector(`[data-review-status="${id}"]`).value;const note=rows.querySelector(`[data-review-note="${id}"]`).value;const rr=await fetch(`/api/audit/${id}/review`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({status,note})});const rd=await rr.json();if(!rr.ok)alert(rd.detail||'Could not save review');else{b.textContent='Saved';setTimeout(()=>b.textContent='Save review',1200);}}));
    const imp=document.getElementById('recent-imports');imp.innerHTML=d.imports.length?d.imports.map(i=>`<div class="recent-item"><b>${esc(i.filename)}</b><span>${fmt(i.row_count)} records · ${new Date(i.created_at).toLocaleString()}</span></div>`).join(''):'No decision files imported yet.';
  }catch(e){console.error(e);}
}
document.getElementById('refresh-audit').addEventListener('click',loadAudit);
async function refreshOverview(){await loadAudit();await loadPolicies();}

async function refreshOverview(){await loadAudit();await loadPolicies();}

// Bulk policy record import.
let policyPreviewToken = null;
const policyFile = document.getElementById('policy-file');
policyFile.addEventListener('change', () => document.getElementById('policy-file-name').textContent = policyFile.files[0]?.name || 'No file selected');
document.getElementById('policy-upload-form').addEventListener('submit', async e => {
  e.preventDefault(); const msg = document.getElementById('policy-import-message');
  try {
    const fd = new FormData(); fd.append('file', policyFile.files[0]);
    const r = await fetch('/api/policies/import/preview', {method:'POST', body:fd}); const d = await r.json();
    if (!r.ok) throw new Error(d.detail || 'Policy preview failed');
    policyPreviewToken = d.token;
    document.getElementById('policy-preview-summary').textContent = `${d.filename} · ${fmt(d.row_count)} policy records · ${d.headers.length} columns`;
    const suggestions = {name:['name','policy_name','control_name','title'],description:['description','policy_description','intent'],trigger_field:['trigger_field'],trigger_operator:['trigger_operator'],trigger_value:['trigger_value'],required_field:['required_field'],required_operator:['required_operator'],required_value:['required_value'],severity:['severity','risk'],vigil_field:['vigil_field','exposure_field']};
    document.getElementById('policy-mapping-fields').innerHTML = d.standard_fields.map(field => {
      const match = d.headers.find(h => suggestions[field]?.includes(h.toLowerCase())) || '';
      const required = ['name','trigger_field','trigger_operator','trigger_value','required_field','required_operator','required_value'].includes(field);
      return `<label>${esc(field)}${required?' *':''}<select data-policy-map="${field}"><option value="">— Do not map —</option>${d.headers.map(h=>`<option value="${esc(h)}" ${h===match?'selected':''}>${esc(h)}</option>`).join('')}</select></label>`;
    }).join('');
    document.getElementById('policy-preview-table').innerHTML = `<div class="table-wrap"><table><thead><tr>${d.headers.slice(0,8).map(h=>`<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${(d.sample||[]).map(row=>`<tr>${d.headers.slice(0,8).map(h=>`<td>${esc(row[h])}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
    document.getElementById('policy-mapping-panel').hidden = false; msg.textContent = 'Review the suggested field mapping, then create policies.';
  } catch(err) { msg.textContent = 'Error: ' + err.message; }
});
document.getElementById('commit-policy-import').addEventListener('click', async () => {
  if (!policyPreviewToken) return;
  const button = document.getElementById('commit-policy-import'), msg = document.getElementById('policy-commit-message'); button.disabled = true;
  try {
    const mapping = {}; document.querySelectorAll('[data-policy-map]').forEach(el => mapping[el.dataset.policyMap] = el.value);
    const fd = new FormData(); fd.append('token', policyPreviewToken); fd.append('mapping', JSON.stringify(mapping));
    const r = await fetch('/api/policies/import/commit', {method:'POST', body:fd}); const d = await r.json();
    if (!r.ok) throw new Error(d.detail || 'Policy import failed');
    msg.textContent = d.message + (d.errors?.length ? ' First skipped rows: ' + d.errors.map(x=>`#${x.row} ${x.error}`).join('; ') : '');
    policyPreviewToken = null; await loadPolicies(); await refreshOverview();
  } catch(err) { msg.textContent = 'Error: ' + err.message; } finally { button.disabled = false; }
});

// Show the local agent integration endpoint and its per-installation key.
async function loadIntegrationDetails() {
  try {
    const d = await fetch('/api/integration').then(r => r.json());
    document.getElementById('integration-key').value = d.api_key;
    document.getElementById('integration-status').textContent = 'Ready for agents running on this computer. Keep this key private.';
  } catch (e) { document.getElementById('integration-status').textContent = 'Could not load integration details: ' + e.message; }
}
document.getElementById('copy-integration-key').addEventListener('click', async () => {
  const key = document.getElementById('integration-key').value;
  try { await navigator.clipboard.writeText(key); document.getElementById('copy-integration-key').textContent = 'Copied'; }
  catch { document.getElementById('integration-status').textContent = 'Select and copy the key manually.'; }
});
loadIntegrationDetails();


document.getElementById('manual-decision-form').addEventListener('submit',async e=>{e.preventDefault();const form=e.currentTarget,data=Object.fromEntries(new FormData(form).entries());data.amount=data.amount===''?null:Number(data.amount);data.manager_approval=data.manager_approval===''?null:data.manager_approval==='true';const msg=document.getElementById('manual-decision-status');try{const r=await fetch('/api/manual/decision',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});const d=await r.json();if(!r.ok)throw new Error(d.detail||'Could not save decision');msg.textContent=d.message;form.reset();await refreshOverview();await loadAudit();await loadDecisions();}catch(err){msg.textContent='Error: '+err.message;}});

// Narrative policy document reader: model-generated drafts are reviewable and never auto-activated.
let policyDocumentToken=null;
const policyDoc=document.getElementById('policy-document');
policyDoc.addEventListener('change',()=>document.getElementById('policy-document-name').textContent=policyDoc.files[0]?.name||'No file selected');
document.getElementById('policy-document-form').addEventListener('submit',async e=>{
  e.preventDefault();const msg=document.getElementById('policy-reader-status'),file=policyDoc.files[0],[provider,model]=selectedModel();if(!file){msg.textContent='Choose a policy file.';return;}const ext=file.name.split('.').pop().toLowerCase();if(['csv','json','xlsx'].includes(ext)){const dt=new DataTransfer();dt.items.add(file);document.getElementById('policy-file').files=dt.files;document.getElementById('policy-upload-form').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}));document.getElementById('policy-import-message').textContent='Previewing structured policy records…';return;}if(!model){msg.textContent='Choose a model in Chat first.';return;}
  msg.textContent='Reading policy file with the selected model…';
  try{const fd=new FormData();fd.append('file',file);fd.append('provider',provider);fd.append('model',model);const r=await fetch('/api/policies/document/preview',{method:'POST',body:fd});const d=await r.json();if(!r.ok)throw new Error(d.detail||'Reader failed');policyDocumentToken=d.token;
    const box=document.getElementById('policy-drafts');box.hidden=false;const btn=document.getElementById('approve-policy-drafts');btn.hidden=false;
    box.innerHTML=d.drafts.length?d.drafts.map((x,i)=>`<label class="draft-card"><div class="draft-check"><input type="checkbox" data-draft-index="${i}" checked><b>${esc(x.name)}</b><span class="confidence">${Math.round((x.confidence||0)*100)}% confidence</span></div><p>${esc(x.description||'')}</p><div class="draft-rule"><b>IF</b> ${esc(x.trigger_field)} ${esc(x.trigger_operator)} ${esc(x.trigger_value)} <b>THEN</b> ${esc(x.required_field)} ${esc(x.required_operator)} ${esc(x.required_value)}</div><small>Source: “${esc(x.source_excerpt||'No excerpt returned')}”</small>${x.assumptions?`<p class="risk">Assumptions / review needed: ${esc(x.assumptions)}</p>`:''}<div class="draft-edit"><label>Rule name<input data-edit="name" data-index="${i}" value="${esc(x.name)}"></label><label>Severity<select data-edit="severity" data-index="${i}">${['Critical','High','Medium','Low'].map(v=>`<option ${v===(x.severity||'High')?'selected':''}>${v}</option>`).join('')}</select></label></div></label>`).join(''):'<div class="empty">No rules could be safely mapped to the current two-condition policy format. Use manual policy settings or upload a structured policy file.</div>';
    btn.disabled=!d.drafts.length;msg.textContent=`${d.message} ${d.skipped||0} candidate(s) omitted because required conditions were unclear or unsupported.`;
  }catch(err){msg.textContent='Error: '+err.message;}
});
document.getElementById('approve-policy-drafts').addEventListener('click',async()=>{
  if(!policyDocumentToken)return;const msg=document.getElementById('policy-draft-commit'),selected=[...document.querySelectorAll('[data-draft-index]:checked')].map(x=>Number(x.dataset.draftIndex));
  if(!selected.length){msg.textContent='Select at least one rule.';return;}
  // Send edited names/severity back as part of the selected index list; all other extracted fields remain visible for manual review.
  const edits={};document.querySelectorAll('[data-edit]').forEach(el=>{const i=el.dataset.index;edits[i]=edits[i]||{};edits[i][el.dataset.edit]=el.value;});const fd=new FormData();fd.append('token',policyDocumentToken);fd.append('selected',JSON.stringify(selected));fd.append('edits',JSON.stringify(edits));
  try{const r=await fetch('/api/policies/document/commit',{method:'POST',body:fd});const d=await r.json();if(!r.ok)throw new Error(d.detail||'Could not approve rules');msg.textContent=d.message;policyDocumentToken=null;document.getElementById('approve-policy-drafts').hidden=true;await loadPolicies();await refreshOverview();}catch(e){msg.textContent='Error: '+e.message;}
});

// Light/dark toggle (remembers your choice).
document.getElementById('theme-toggle').addEventListener('click',()=>{const next=document.documentElement.getAttribute('data-theme')==='light'?'dark':'light';document.documentElement.setAttribute('data-theme',next);try{localStorage.setItem('vigil-theme',next);}catch(e){}});

loadProviders();loadHistory();showView(location.hash.slice(1)||'chat');
// Pick up local servers that are started after the app.
setInterval(()=>{if(!document.hidden&&(!providers.some(p=>p.models.length)||$('connection').classList.contains('active-view')))loadProviders();},10000);

/* Policy alerts: unreviewed violations, including ones synced from the ERP. */
async function checkAlerts(){
  try{const d=await api('/api/audit');const open=d.rows.filter(r=>r.result==='Violation'&&r.review_status==='Unreviewed');
    const link=document.querySelector('.nav[data-view="audit"] span');
    link.innerHTML='Policy audits'+(open.length?` <b class="pill bad">${open.length} alert${open.length>1?'s':''}</b>`:'');
    if($('audit').classList.contains('active-view')) loadAudit();
  }catch(e){}
}
checkAlerts();setInterval(()=>{if(!document.hidden&&!$('audit').contains(document.activeElement))checkAlerts();},5000);
