PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Agencovery runs</title>
<style>
body{font-family:system-ui,sans-serif;margin:24px;color:#1b1f23}
table{border-collapse:collapse;width:100%}
th,td{border-bottom:1px solid #d0d7de;padding:6px 10px;text-align:left;font-size:14px}
.bar{background:#e6eaef;width:140px;height:14px;border-radius:3px;overflow:hidden}
.bar span{display:block;height:14px;background:#2f81f7}
.DONE{color:#1a7f37}.CRASHED{color:#cf222e;font-weight:600}.WORKING{color:#9a6700}
.NEEDS_REVIEW{color:#8250df;font-weight:600}.NOT_STARTED,.STOPPED{color:#57606a}
button{padding:3px 10px}
#msg{margin:10px 0;min-height:20px}
.tl{font-family:ui-monospace,monospace;font-size:12px;white-space:pre;background:#f6f8fa;padding:8px}
</style></head><body>
<h2>Agencovery runs</h2>
<div id="sum"></div>
<label>Agent
<select id="agent" onchange="load()"><option value="">All agents</option></select>
</label>
<button id="all" onclick="recAll()">Recover all crashed</button>
<div id="msg"></div>
<table><thead><tr><th>Run</th><th>Agent</th><th>Job</th><th>Health</th><th>State</th><th>Progress</th>
<th>Generation</th><th>Resumes</th><th>Open effects</th><th>Last event</th><th></th></tr></thead>
<tbody id="rows"></tbody></table>
<h3>Timeline</h3><div id="tl" class="tl">Select a run.</div>
<script>
const H={'X-Agencovery':'1'};
async function load(){
  const sel=document.getElementById('agent');const cur=sel.value;
  const r=await fetch('/api/runs?agent='+encodeURIComponent(cur));const d=await r.json();
  const all=await (await fetch('/api/runs')).json();
  const names=[...new Set(all.runs.map(x=>x.principal))].sort();
  if(sel.options.length!==names.length+1){
    sel.innerHTML='<option value="">All agents</option>'+
      names.map(n=>'<option>'+n+'</option>').join('');
    sel.value=cur;
  }
  const c={};d.runs.forEach(x=>c[x.health]=(c[x.health]||0)+1);
  document.getElementById('sum').textContent=d.runs.length+' runs. '+
    Object.entries(c).map(([k,v])=>k+' '+v).join(', ')+
    (d.queued?'. Waiting to start: '+d.queued:'');
  document.getElementById('rows').innerHTML=d.runs.map(x=>{
    const p=x.percent===null?'unknown':x.percent+'%';
    const w=x.percent===null?0:x.percent;
    const b=x.health==='CRASHED'?'<button onclick="rec(\\''+x.run_id+
      '\\')">Recover</button>':x.health==='NEEDS_REVIEW'?'<button onclick="res(\\''+x.run_id+
      '\\')">Resolve</button>':'';
    return '<tr><td><a href="#" onclick="tl(\\''+x.run_id+'\\');return false">'+x.run_id.slice(-8)+
    '</a></td><td>'+x.principal+'</td><td>'+x.code_revision+
    '</td><td class="'+x.health+'">'+x.health+'</td><td>'+x.state+
    '</td><td><div class="bar"><span style="width:'+w+'%"></span></div>'+p+'</td><td>'+x.generation+
    '</td><td>'+x.resumes+'</td><td>'+x.effects_open+'</td><td>'+x.last_kind+'</td><td>'+b+'</td></tr>';
  }).join('');
}
async function rec(id){
  const r=await fetch('/api/recover',{method:'POST',headers:H,body:JSON.stringify({run_id:id})});
  let d={};try{d=await r.json();}catch(e){d={error:'no reply'};}
  document.getElementById('msg').textContent=
    r.ok?'Recovery started for '+id.slice(-8):'Error: '+d.error;
  load();
}
async function res(id){
  const v=prompt('Decision for the open effect: NOT_HAPPENED, HAPPENED or STOP');
  if(!v)return;
  let g=null;
  if(v==='HAPPENED'){g=prompt('Result digest of the effect');if(!g)return;}
  const r=await fetch('/api/resolve',{method:'POST',headers:H,
    body:JSON.stringify({run_id:id,decision:v,result_digest:g})});
  let d={};try{d=await r.json();}catch(e){d={error:'no reply'};}
  document.getElementById('msg').textContent=
    r.ok?'Resolved '+id.slice(-8)+' as '+v:'Error: '+d.error;
  load();
}
async function recAll(){
  const r=await fetch('/api/recover_all',{method:'POST',headers:H,body:'{}'});
  let d={};try{d=await r.json();}catch(e){d={error:'no reply'};}
  document.getElementById('msg').textContent=
    r.ok?'Queued '+d.queued+' crashed runs':'Error: '+d.error;
  load();
}
async function tl(id){
  const r=await fetch('/api/run?id='+encodeURIComponent(id));const d=await r.json();
  document.getElementById('tl').textContent=d.events.map(
    e=>e.seq+' g'+e.generation+' '+e.kind+' '+e.key).join('\\n');
}
load();setInterval(load,1500);
</script></body></html>
"""
