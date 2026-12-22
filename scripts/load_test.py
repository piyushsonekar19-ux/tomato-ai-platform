"""50 parallel SSE requests; requires ENABLE_EVAL_HOOKS=1 and admin token."""
import argparse,asyncio,json,os,time,math,statistics
import httpx
async def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--url",default="http://127.0.0.1:8000")
    ap.add_argument("--admin-url",default=None)
    ap.add_argument("--concurrency",type=int,default=50)
    args=ap.parse_args()
    token=os.environ["ADMIN_TOKEN"]
    async with httpx.AsyncClient(base_url=args.url,timeout=90,trust_env=False,limits=httpx.Limits(max_connections=args.concurrency+10)) as client:
        team=await client.post("/api/eval/team",json={"rpm":args.concurrency*2,"budget_inr":1000,"token_budget":10000000});team.raise_for_status()
        key=team.json()["api_key"]
        async def call(i):
            started=time.perf_counter()
            async with client.stream("POST","/v1/chat/completions",headers={"Authorization":"Bearer "+key},json={"model":"auto","messages":[{"role":"user","content":"Say hello"}],"max_tokens":64,"stream":True,"stream_options":{"include_usage":True}}) as r:
                done=False
                async for line in r.aiter_lines():
                    if line=="data: [DONE]":done=True
                return {"status":r.status_code,"id":r.headers.get("X-Trace-Id"),"done":done,"client_ms":(time.perf_counter()-started)*1000}
        start=time.perf_counter()
        results=await asyncio.gather(*(call(i) for i in range(args.concurrency)))
        elapsed=time.perf_counter()-start
    await asyncio.sleep(2)
    ids={x["id"] for x in results if x["id"]}
    async with httpx.AsyncClient(base_url=args.admin_url or args.url,trust_env=False,timeout=30) as c:
        r=await c.get("/api/admin/traces?limit=500",headers={"Authorization":"Bearer "+token});r.raise_for_status()
    ts=[t for t in r.json() if t["id"] in ids]
    def p95(data):return round(sorted(data)[max(0,math.ceil(.95*len(data))-1)],2) if data else None
    report={"concurrency":args.concurrency,"successful":sum(x["status"]==200 and x["done"] for x in results),"elapsed_s":round(elapsed,2),"client_p95_ms":p95([x["client_ms"] for x in results]),"traces_found":len(ts),"gateway_overhead_p95_ms":p95([t["overhead_ms"] for t in ts]),"provider_time_p95_ms":p95([t["provider_ms"] for t in ts])}
    print(json.dumps(report,indent=2))
if __name__=="__main__":asyncio.run(main())
