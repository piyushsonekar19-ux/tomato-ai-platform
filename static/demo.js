"use strict";
const $=id=>document.getElementById(id), output=$("demo-content"), notice=$("demo-notice");
const escapeText=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const e=escapeText, money=v=>"₹"+Number(v||0).toFixed(4), pct=v=>(100*Number(v||0)).toFixed(1)+"%";
const badge=v=>'<span class="badge">'+e(v)+'</span>';
const table=(heads,rows)=>'<div class="table-wrap"><table><thead><tr>'+heads.map(x=>'<th>'+e(x)+'</th>').join("")+'</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(x=>'<td>'+e(x)+'</td>').join("")+'</tr>').join("")+'</tbody></table></div>';
const panel=(title,html)=>'<div class="panel"><h2>'+e(title)+'</h2>'+html+'</div>';
const empty='<div class="empty">No records yet.</div>';
const titles={overview:"Overview",teams:"Teams & budgets",traces:"Request traces",prompts:"Prompt registry",evals:"Evaluations",agent:"Refund agent"};
let state=null, view="overview", agentResult=null, busy=false;
async function api(url,method="GET"){
    const r=await fetch(url,{method,headers:{"Accept":"application/json"},cache:"no-store"});
    const d=await r.json();
    if(!r.ok)throw Error(typeof d.detail==="string"?d.detail:"Request failed");
    return d;
}
function error(msg){notice.innerHTML='<div class="note error">'+e(msg)+'</div>'}
function metrics(s){
    const m=s.metrics, items=[["Requests",m.requests,"Recent 24h sample"],["p50 latency",m.p50_ms+" ms","End-to-end"],["p95 latency",m.p95_ms+" ms","End-to-end"],["Error rate",pct(m.error_rate),"HTTP errors"],["Cache hit rate",pct(m.cache_hit_rate),"Eligible calls"],["Estimated spend",money(m.cost_inr),"Sampled requests"]];
    const cards='<div class="metrics">'+items.map(x=>'<div class="metric"><label>'+e(x[0])+'</label><strong>'+e(x[1])+'</strong><small>'+e(x[2])+'</small></div>').join("")+'</div>';
    const providers='<div class="provider-list">'+s.providers.map(p=>'<div class="provider">'+badge(s.mode==="real"?"Real provider configured":"Mock mode")+'<strong>'+e(p.name)+'</strong><small>'+e(p.model)+'</small></div>').join("")+'</div>';
    return cards+providers+panel("Provider activity",table(["Provider","Requests","Estimated cost"],m.spend_by_provider.map(x=>[x.provider,x.requests,money(x.cost_inr)]))+'<p class="hint">Anonymized aggregate, up to 200 recent records within 24 hours, excluding shadow traffic.</p>')+panel("Routing & resilience","<p>"+e(m.fallbacks)+" recorded fallback requests. Team policies support cheapest, fastest and best quality routing.</p><div class='demo-actions'><button id='try-agent'>Try refund agent</button><a class='admin-link' href='/docs'>API reference</a></div>");
}
function teams(s){const d=s.demo_limits;return panel("Public demo budget",table(["Control","Limit"],[["Shared requests / minute",d.per_minute],["Shared agent runs / day",d.per_day],["Shared agent runs / month",d.per_month],["Monthly gateway budget",money(d.budget_inr)],["Remaining today",d.remaining_today],["Remaining this month",d.remaining_month]])+"<p>Team creation, API key management and policy editing require admin access. Public demos use a dedicated server-side team.</p>")+panel("Routing policies",table(["Policy","Behavior"],[["cheapest","Based on configured model rates"],["fastest","Configured relative speed"],["best_quality","Configured quality ranking"]]))}
function traces(s){return panel("Public demo request traces","<p>Only the dedicated demo team's allowlisted metadata is shown. Run the refund agent to generate traces, then refresh after the async worker persists them.</p>"+(s.recent_traces.length?table(["Trace","Provider","Policy","Status","Latency","Tokens","Cost","Cache","Fallback"],s.recent_traces.map(x=>[x.id.slice(0,12),x.provider,x.route,x.status,x.latency_ms+" ms",x.tokens,money(x.cost_inr),x.cache_hit?"HIT":"MISS",x.fallback?"Yes":"No"])):empty))}
function prompts(s){return panel("Refund classifier versions","<p>Live version registry for the seeded refund classifier. Editing and promotion are admin-only.</p>"+(s.prompt_versions.length?table(["Prompt","Version","Status"],s.prompt_versions.map(x=>["refund_classifier","v"+x.version,x.active?"Active":"Archived"])):empty))}
function evals(s){return panel("Completed model comparison","<p>Real historical results for the seeded refund dataset. Accuracy is exact-match on the small demo dataset; cost is estimated. New runs are admin-only.</p>"+(s.eval_results.length?table(["Version","Model","Accuracy","Mean latency","Cost"],s.eval_results.map(x=>["v"+x.version,x.model,pct(x.accuracy),x.latency_ms+" ms",money(x.cost_inr)])):empty))}
function agentView(s){return '<div class="split">'+panel("Refund eligibility agent","<p>Choose a fictional order. The live agent uses the gateway and the get_order tool. This demo cannot issue refunds.</p><form id='demo-agent-form' class='demo-agent-form'><label class='field'>Mock order<select id='demo-order'>"+s.orders.map(x=>'<option value="'+e(x.id)+'">'+e(x.id)+'</option>').join("")+"</select></label><button "+(busy||!s.demo_limits.agent_available?"disabled":"")+">"+(busy?"Checking order…":"Check eligibility")+"</button></form><p class='hint'>Shared demo allowance: "+e(s.demo_limits.remaining_today)+" today, "+e(s.demo_limits.remaining_month)+" this month.</p><div id='demo-agent-result'></div>")+panel("Fictional orders",table(["Order","Amount","Status","Days","Refunded"],s.orders.map(x=>[x.id,money(x.amount),x.status,x.days,x.refunded?"Yes":"No"])))+'</div>'}
function renderResult(){if(view!=="agent"||!agentResult||!$("demo-agent-result"))return;const r=agentResult;$("demo-agent-result").innerHTML='<div class="demo-result"><h2>Agent response</h2><p>'+e(r.answer)+'</p><h2>Tool activity</h2><pre>'+e(JSON.stringify(r.events,null,2))+'</pre><h2>Trace IDs</h2>'+r.trace_ids.map(id=>'<p class="trace-id">'+e(id)+'</p>').join("")+'</div>'}
function render(){if(!state)return;const views={overview:metrics,teams,traces,prompts,evals,agent:agentView};output.innerHTML=views[view](state);if($("try-agent"))$("try-agent").onclick=()=>changeView("agent");if(view==="agent"){renderResult();$("demo-agent-form").onsubmit=async ev=>{ev.preventDefault();if(busy)return;let order=$("demo-order").value;busy=true;notice.innerHTML="";agentResult=null;render();try{agentResult=await api("/api/demo/agent/"+encodeURIComponent(order),"POST")}catch(err){error(err.message)}finally{busy=false;render();refresh(false)}}}}
function changeView(v){view=v;$("demo-title").textContent=titles[v];document.querySelectorAll("#demo-nav button").forEach(b=>b.classList.toggle("active",b.dataset.view===v));notice.innerHTML="";render()}
async function refresh(showError=true){try{state=await api("/api/demo/snapshot");render()}catch(err){if(showError)error(err.message+" — refresh to retry.")}}
document.querySelectorAll("#demo-nav button").forEach(b=>b.onclick=()=>changeView(b.dataset.view));
$("demo-refresh").onclick=()=>{notice.innerHTML="";refresh()};
refresh();
