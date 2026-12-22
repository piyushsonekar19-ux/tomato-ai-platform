import json,math,time,secrets
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI,Depends,HTTPException,Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from . import config, agent, public_demo
from .gateway import team_data
from .store import db,uid,dumps,month
from .guards import redact

@asynccontextmanager
async def lifespan(app):
    db.init();yield
app=FastAPI(title="Tomato Control Plane",lifespan=lifespan)
ROOT=Path(__file__).resolve().parent.parent
app.mount("/static",StaticFiles(directory=str(ROOT/"static")),name="static")

def admin(request:Request):
    if not config.ADMIN_TOKEN:raise HTTPException(503,"ADMIN_TOKEN must be configured")
    if not secrets.compare_digest(request.headers.get("authorization",""),"Bearer "+config.ADMIN_TOKEN):raise HTTPException(401,"Admin token required")

app.include_router(public_demo.router)
@app.get("/")
def index():return FileResponse(ROOT/"static"/("demo.html" if config.PUBLIC_DEMO else "index.html"))
@app.get("/admin")
def admin_page():return FileResponse(ROOT/"static"/"index.html")
@app.get("/health")
def health():return {"status":"ok"}
@app.get("/api/admin/teams",dependencies=[Depends(admin)])
def teams():
    rows=db.all("SELECT t.*,u.tokens,u.inr FROM teams t LEFT JOIN usage u ON t.id=u.team_id AND u.period=? ORDER BY t.created DESC",(month(),))
    for r in rows:r["blocked_topics"]=json.loads(r["blocked_topics"])
    return rows
@app.post("/api/admin/teams",dependencies=[Depends(admin)])
async def create_team(request:Request):
    try:tid,key=db.create_team(team_data(await request.json()));return {"id":tid,"api_key":key}
    except (ValueError,TypeError) as exc:raise HTTPException(400,str(exc))
@app.patch("/api/admin/teams/{tid}",dependencies=[Depends(admin)])
async def update_team(tid:str,request:Request):
    current=db.one("SELECT * FROM teams WHERE id=?",(tid,))
    if not current:raise HTTPException(404,"Team not found")
    try:data=team_data(await request.json())
    except (ValueError,TypeError) as exc:raise HTTPException(400,str(exc))
    fields={k:v for k,v in data.items() if k in {"name","rpm","token_budget","budget_inr","policy","blocked_topics","cache_ttl","cache_threshold"}}
    if fields:
        if "blocked_topics" in fields:fields["blocked_topics"]=dumps(fields["blocked_topics"])
        db.write("UPDATE teams SET "+",".join(k+"=?" for k in fields)+" WHERE id=?",(*fields.values(),tid))
    return {"ok":True}
@app.get("/api/admin/teams/{tid}/keys",dependencies=[Depends(admin)])
def keys(tid:str):return db.all("SELECT id,prefix,active,created FROM api_keys WHERE team_id=?",(tid,))
@app.post("/api/admin/teams/{tid}/keys",dependencies=[Depends(admin)])
def create_key(tid:str):
    try:return {"api_key":db.new_key(tid)}
    except KeyError:raise HTTPException(404,"Team not found")
@app.delete("/api/admin/keys/{kid}",dependencies=[Depends(admin)])
def revoke(kid:str):
    db.write("UPDATE api_keys SET active=0 WHERE id=?",(kid,));return {"ok":True}
@app.get("/api/admin/traces",dependencies=[Depends(admin)])
def trace_list(team_id:str="",limit:int=100):
    rows=db.all("SELECT data FROM traces "+("WHERE team_id=? " if team_id else "")+"ORDER BY created DESC LIMIT ?",((team_id,min(max(limit,1),500)) if team_id else (min(max(limit,1),500),)))
    return [json.loads(x["data"]) for x in rows]
@app.get("/api/admin/metrics",dependencies=[Depends(admin)])
def metrics():
    rows=db.all("SELECT data FROM traces WHERE created>? ORDER BY created DESC",(time.time()-86400,))
    all_traces=[json.loads(x["data"]) for x in rows];ts=[x for x in all_traces if x.get("kind")!="shadow"]; shadows=[x for x in all_traces if x.get("kind")=="shadow"];l=sorted(x["latency_ms"] for x in ts)
    q=lambda p:round(l[max(0,math.ceil(p*len(l))-1)],1) if l else 0
    spend={}
    for t in all_traces:spend[t["team_id"]]=spend.get(t["team_id"],0)+t["cost_inr"]
    names={x["id"]:x["name"] for x in db.all("SELECT id,name FROM teams")}
    eligible=sum(x.get("cache_eligible",False) for x in ts)
    experiments=[]
    for variant in ("control","candidate"):
        group=[x for x in ts if x.get("ab_variant")==variant]
        if group:experiments.append({"variant":variant,"requests":len(group),"success_rate":sum(x["status"]<400 for x in group)/len(group),"mean_latency_ms":sum(x["latency_ms"] for x in group)/len(group),"cost_inr":sum(x["cost_inr"] for x in group)})
    matchable=[x for x in shadows if "exact_match" in x]
    return {"ab_variants":experiments,"shadow":{"requests":len(shadows),"completed":len(matchable),"exact_agreement_rate":sum(x["exact_match"] for x in matchable)/max(1,len(matchable)),"mean_latency_ms":sum(x["latency_ms"] for x in shadows)/max(1,len(shadows)),"cost_inr":sum(x["cost_inr"] for x in shadows)},"requests":len(ts),"p50_ms":q(.5),"p95_ms":q(.95),"error_rate":sum(x["status"]>=400 for x in ts)/max(len(ts),1),"cache_hit_rate":sum(x["cache_hit"] for x in ts)/max(eligible,1),"cost_inr":sum(spend.values()),"spend_by_team":[{"team_id":k,"team":names.get(k,k),"inr":v} for k,v in sorted(spend.items(),key=lambda z:-z[1])],"fallbacks":sum(x["fallback"] for x in ts)}
@app.get("/api/admin/prompts",dependencies=[Depends(admin)])
def prompts():return db.all("SELECT * FROM prompts ORDER BY name,version DESC")
@app.post("/api/admin/prompts",dependencies=[Depends(admin)])
async def add_prompt(request:Request):
    d=await request.json();name=d.get("name");template=d.get("template")
    if not isinstance(name,str) or not isinstance(template,str) or not name or not template:raise HTTPException(400,"name and template required")
    template,_=redact(template)
    with db.tx(True) as c:
        db.lock(c,"prompt:"+name)
        r=db.execute(c,"SELECT MAX(version) AS version FROM prompts WHERE name=?",(name,)).fetchone()
        v=(r["version"] or 0)+1
        db.execute(c,"INSERT INTO prompts VALUES (?,?,?,?,?)",(name,v,template,int(v==1),time.time()))
    return {"version":v}
@app.post("/api/admin/prompts/{name}/{version}/promote",dependencies=[Depends(admin)])
def promote(name:str,version:int):
    try:db.promote(name,version);return {"ok":True}
    except KeyError:raise HTTPException(404,"Prompt version not found")
@app.get("/api/admin/datasets",dependencies=[Depends(admin)])
def datasets():
    rows=db.all("SELECT * FROM datasets")
    for r in rows:r["cases"]=json.loads(r["cases"])
    return rows
@app.post("/api/admin/datasets",dependencies=[Depends(admin)])
async def add_dataset(request:Request):
    d=await request.json();cases,_=redact(d.get("cases",[]))
    if not isinstance(cases,list) or not 1<=len(cases)<=100 or not all(isinstance(c,dict) and "expected" in c and isinstance(c.get("variables",{}),dict) for c in cases):raise HTTPException(400,"Invalid dataset cases")
    i=uid();db.write("INSERT INTO datasets VALUES (?,?,?,?)",(i,str(d.get("name","Dataset")),dumps(cases),time.time()));return {"id":i}
@app.get("/api/admin/evals",dependencies=[Depends(admin)])
def evals():
    rows=db.all("SELECT * FROM eval_jobs ORDER BY created DESC LIMIT 50")
    for r in rows:r["payload"]=json.loads(r["payload"]);r["result"]=json.loads(r["result"]) if r["result"] else None
    return rows
@app.post("/api/admin/evals",dependencies=[Depends(admin)])
async def start_eval(request:Request):
    d=await request.json();models=[p.model for p in config.providers() if p.key or config.MOCK]
    d={"prompt":d.get("prompt","refund_classifier"),"dataset_id":d.get("dataset_id","refund-demo"),"versions":d.get("versions",[1,2]),"models":d.get("models",models)}
    if len(d["versions"])!=2 or len(d["models"])!=2 or not all(x in models for x in d["models"]):raise HTTPException(400,"Choose 2 versions and 2 configured models")
    i=uid();db.write("INSERT INTO eval_jobs VALUES (?,?,?,?,?)",(i,dumps(d),"queued",None,time.time()));return {"id":i}
@app.get("/api/admin/orders",dependencies=[Depends(admin)])
def orders():return db.all("SELECT * FROM orders")
@app.post("/api/agent",dependencies=[Depends(admin)])
async def run_agent(request:Request):
    if not config.DEMO_KEY:raise HTTPException(503,"DEMO_API_KEY not configured")
    d=await request.json()
    return await agent.run(str(d.get("message",""))[:2000],config.DEMO_KEY,bool(d.get("confirm",False)))
