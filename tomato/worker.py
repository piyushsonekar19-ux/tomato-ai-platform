"""Independent trace consumer and asynchronous evaluation runner."""
import asyncio,json,logging,time
import httpx
from . import config,traces
from .store import db,dumps

log=logging.getLogger("tomato.worker")
def drain_db():
    with db.tx(True) as c:
        db.lock(c,"trace-drain")
        rows=db.execute(c,"SELECT * FROM trace_queue ORDER BY created LIMIT 100").fetchall()
        for row in rows:
            t=json.loads(row["payload"])
            db.execute(c,"INSERT INTO traces VALUES (?,?,?,?) ON CONFLICT(id) DO NOTHING",(t["id"],t["team_id"],dumps(t),t["created"]))
            db.execute(c,"DELETE FROM trace_queue WHERE id=?",(row["id"],))
def drain_redis(r):
    # A single consumer group; recover pending entries abandoned by a dead worker.
    group="tomato-workers";consumer="trace-worker"
    try:r.xgroup_create("tomato:traces",group,id="0",mkstream=True)
    except Exception as exc:
        if "BUSYGROUP" not in str(exc):raise
    pending=r.xreadgroup(group,consumer,{"tomato:traces":"0"},count=100)
    messages=pending if pending and pending[0][1] else r.xreadgroup(group,consumer,{"tomato:traces":">"},count=100,block=10)
    for _,entries in messages:
        for mid,fields in entries:
            traces.persist(json.loads(fields[b"payload"]))
            r.xack("tomato:traces",group,mid)
            r.xdel("tomato:traces",mid)
def claim():
    with db.tx(True) as c:
        db.lock(c,"eval-jobs")
        row=db.execute(c,"SELECT * FROM eval_jobs WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
        if row:db.execute(c,"UPDATE eval_jobs SET status='running' WHERE id=?",(row["id"],))
        return dict(row) if row else None
async def evaluate(job):
    p=json.loads(job["payload"]); dataset=db.one("SELECT * FROM datasets WHERE id=?",(p["dataset_id"],))
    if not dataset:raise ValueError("Dataset not found")
    cases=json.loads(dataset["cases"]); result=[]
    _,key=await asyncio.to_thread(db.create_team,{"name":"Eval "+job["id"][:8],"rpm":1000,"budget_inr":1000,"token_budget":5000000,"cache_ttl":0})
    async with httpx.AsyncClient(timeout=90,trust_env=False) as client:
        for version in p["versions"]:
            for model in p["models"]:
                outcomes=[]
                for case in cases:
                    start=time.perf_counter()
                    try:
                        prompt,_=db.render_prompt(p["prompt"],case.get("variables",{}),version)
                        response=await client.post(config.GATEWAY_URL.rstrip("/")+"/v1/chat/completions",headers={"Authorization":"Bearer "+key},json={"model":model,"messages":[{"role":"user","content":prompt}],"temperature":0,"max_tokens":128})
                        response.raise_for_status();body=response.json()
                        answer=str(body["choices"][0]["message"].get("content") or "").strip()
                        actual=body["model"]; expected=str(case["expected"]).strip()
                        provider=next((x for x in config.providers() if x.model==actual),None)
                        u=body.get("usage") or {}
                        cost=(u.get("prompt_tokens",0)*provider.input_usd+u.get("completion_tokens",0)*provider.output_usd)*config.USD_INR/1e6 if provider else 0
                        correct=answer.casefold()==expected.casefold() and actual==model
                        outcomes.append({"expected":expected,"answer":answer,"correct":correct,"actual_model":actual,"latency_ms":(time.perf_counter()-start)*1000,"cost_inr":cost,"trace_id":response.headers.get("X-Trace-Id"),"error":None if actual==model else "fallback"})
                    except Exception:
                        outcomes.append({"correct":False,"latency_ms":(time.perf_counter()-start)*1000,"cost_inr":0,"error":"request_failed"})
                result.append({"version":version,"model":model,"accuracy":sum(x["correct"] for x in outcomes)/max(1,len(outcomes)),"latency_ms":sum(x["latency_ms"] for x in outcomes)/max(1,len(outcomes)),"cost_inr":sum(x["cost_inr"] for x in outcomes),"cases":outcomes})
    return result

async def loop():
    db.init();r=None
    if config.REDIS_URL:
        import redis
        r=redis.Redis.from_url(config.REDIS_URL,socket_timeout=2)
    async def trace_loop():
        while True:
            try:
                if r:await asyncio.to_thread(drain_redis,r)
                await asyncio.to_thread(drain_db)
            except Exception:log.exception("Trace drain failed")
            await asyncio.sleep(.15)
    async def eval_loop():
        while True:
            job=await asyncio.to_thread(claim)
            if job:
                try:
                    result=await evaluate(job);db.write("UPDATE eval_jobs SET status='complete',result=? WHERE id=?",(dumps(result),job["id"]))
                except Exception as exc:
                    log.exception("Evaluation failed");db.write("UPDATE eval_jobs SET status='failed',result=? WHERE id=?",(dumps({"error":"Evaluation failed"}),job["id"]))
            await asyncio.sleep(.3)
    await asyncio.gather(trace_loop(),eval_loop())

if __name__=="__main__":asyncio.run(loop())
