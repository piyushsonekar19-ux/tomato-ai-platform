import asyncio,copy,json,time
from contextlib import asynccontextmanager
from fastapi import FastAPI,Request
from fastapi.responses import JSONResponse,StreamingResponse
from . import config, guards, cache, providers, traces
from .store import db,uid,dumps
from .providers import ProviderError

# Bound detached shadow work to avoid overwhelming provider budgets or memory.
_shadow_tasks=set()

def bucket(trace_id):
    return int(trace_id[:8],16)%100

def experiment_order(ranked,requested,chaos,trace_id):
    if config.AB_PERCENT<=0 or len(ranked)<2 or requested!="auto" or chaos:
        return ranked,None
    if bucket(trace_id)<config.AB_PERCENT:
        return [ranked[1],ranked[0],*ranked[2:]],"candidate"
    return ranked,"control"

@asynccontextmanager
async def lifespan(app):
    await asyncio.to_thread(db.init)
    traces.start()
    yield

app=FastAPI(title="Tomato Gateway",lifespan=lifespan)
def error(status,msg,code):
    return JSONResponse({"error":{"message":msg,"type":"rate_limit_error" if status==429 else "invalid_request_error" if status<500 else "server_error","code":code}},status_code=status,headers={"Retry-After":"60"} if status==429 else {})
def team_data(data):
    if not isinstance(data,dict):raise ValueError("Expected object")
    data=dict(data)
    for k in ("rpm","token_budget","cache_ttl"):
        if k in data and (not isinstance(data[k],int) or isinstance(data[k],bool) or data[k]<0):raise ValueError(k+" must be a non-negative integer")
    if "budget_inr" in data and (not isinstance(data["budget_inr"],(int,float)) or not 0<=data["budget_inr"]<=1e9):raise ValueError("Invalid budget_inr")
    if "cache_threshold" in data and not 0<=float(data["cache_threshold"])<=1:raise ValueError("Invalid threshold")
    if data.get("policy","cheapest") not in ("cheapest","fastest","best_quality"):raise ValueError("Invalid policy")
    if "blocked_topics" in data and (not isinstance(data["blocked_topics"],list) or not all(isinstance(x,str) for x in data["blocked_topics"])):raise ValueError("blocked_topics must be a string array")
    return data

@app.get("/health")
async def health():
    return {"status":"ok","mode":"mock" if config.MOCK else "real","providers":[p.name for p in config.providers() if p.key or config.MOCK]}
@app.get("/api/eval/providers")
async def eval_providers():
    if not config.EVAL_HOOKS:return error(404,"Not found","not_found")
    return {"providers":[p.name for p in config.providers() if p.key or config.MOCK]}
@app.post("/api/eval/team")
async def eval_team(request:Request):
    if not config.EVAL_HOOKS:return error(404,"Not found","not_found")
    try:data=team_data(await request.json())
    except (ValueError,TypeError):return error(400,"Invalid team configuration","invalid_team")
    _,key=await asyncio.to_thread(db.create_team,data)
    return {"api_key":key}
@app.get("/v1/models")
async def models():
    return {"object":"list","data":[{"id":p.model,"object":"model","owned_by":p.name} for p in config.providers() if p.key or config.MOCK]+[{"id":"auto","object":"model","owned_by":"tomato"}]}

class RequestTrace:
    def __init__(self,team,body):
        self.start=time.perf_counter()
        self.data={"id":uid(),"team_id":team["id"],"created":time.time(),"route":team["policy"],"requested_model":guards.redact(str(body.get("model","auto"))[:128])[0],"provider":None,"model":None,"tokens":0,"input_tokens":0,"output_tokens":0,"cost_inr":0.0,"latency_ms":0,"provider_ms":0,"overhead_ms":0,"cache_hit":False,"cache_eligible":False,"fallback":False,"attempts":[],"redactions":0,"status":200,"usage_source":"none","prompt_version":None}
    def attempt(self,p,status,started):
        latency=(time.perf_counter()-started)*1000
        self.data["provider_ms"]+=latency
        self.data["attempts"].append({"provider":p.name,"status":status,"latency_ms":round(latency,2)})
    def bill(self,p,u,source):
        i,o=u;self.data["input_tokens"]+=i;self.data["output_tokens"]+=o;self.data["tokens"]+=i+o;self.data["cost_inr"]+=providers.cost(p,i,o)
        self.data["usage_source"]=source if self.data["usage_source"] in ("none",source) else "mixed"
    def finish(self,status=200):
        self.data["status"]=status
        self.data["latency_ms"]=(time.perf_counter()-self.start)*1000
        self.data["overhead_ms"]=max(0,self.data["latency_ms"]-self.data["provider_ms"])
        traces.submit(self.data.copy())

async def reserve(team,body,p):
    # UTF-8 bytes are a conservative estimate for common tokenizers; include request/tool overhead.
    prompt=len(dumps(body["messages"]).encode())+len(dumps(body.get("tools",[])).encode())+64
    output=int(body.get("max_completion_tokens",body.get("max_tokens",512)))
    return await asyncio.to_thread(db.reserve,team,prompt+output,providers.cost(p,prompt,output))

async def settle(rid,p,u):
    await asyncio.to_thread(db.settle,rid,sum(u),providers.cost(p,*u))

async def nonstream(team,body,ranked,chaos,t):
    last=503
    for index,p in enumerate(ranked):
        if not providers.breaker.acquire(p.name):continue
        for n in range(config.MAX_ATTEMPTS):
            rid=await reserve(team,body,p)
            if not rid:
                providers.breaker.release(p.name)
                return None,429
            started=time.perf_counter()
            try:
                response=await providers.complete(body,p,chaos)
                u=providers.usage(response)
                # Missing reported usage is explicitly marked; use bounded text estimate.
                source="provider" if response.get("usage") else "estimated"
                if source=="estimated":u=(max(1,len(dumps(body["messages"]))//4),max(1,len(dumps(response.get("choices",[])))//4))
                t.attempt(p,200,started)
                await settle(rid,p,u)
                t.bill(p,u,source);providers.breaker.success(p.name)
                t.data.update(provider=p.name,model=p.model,fallback=t.data["fallback"] or index>0)
                return response,200
            except ProviderError as exc:
                t.attempt(p,exc.status,started);await settle(rid,p,(0,0));last=exc.status
                if exc.retryable:providers.breaker.fail(p.name)
                else:providers.breaker.release(p.name)
                if not exc.retryable:break
                if n+1<config.MAX_ATTEMPTS:
                    await asyncio.sleep(.04*2**n)
                    if not providers.breaker.acquire(p.name):break
            except BaseException:
                await settle(rid,p,(0,0));providers.breaker.release(p.name);raise
    return None,502 if last!=429 else 503

async def shadow_compare(team,body,candidate,parent,main_response):
    """Detached comparison; only sanitized cache-eligible plain text is mirrored.
    No prompt or completion contents are persisted in the comparison trace."""
    t=RequestTrace(team,body)
    t.data.update(kind="shadow",parent_trace_id=parent["id"],baseline_provider=parent["provider"])
    try:
        response,status=await nonstream(team,body,[candidate],None,t)
        if response:
            a=str(main_response["choices"][0]["message"].get("content") or "").casefold().strip()
            b=str(response["choices"][0]["message"].get("content") or "").casefold().strip()
            t.data["exact_match"]=a==b
            t.data["baseline_cost_inr"]=parent["cost_inr"]
            t.data["baseline_latency_ms"]=parent["latency_ms"]
        t.finish(status)
    except Exception:
        t.finish(502)

def schedule_shadow(team,body,ranked,chaos,t,response):
    if (not config.SHADOW_PERCENT or chaos or t.data.get("redactions") or
        body.get("model","auto")!="auto" or not cache.eligible(body,0) or
        bucket(t.data["id"])>=config.SHADOW_PERCENT or len(_shadow_tasks)>=20):
        return
    candidate=next((p for p in ranked if p.name!=t.data["provider"]),None)
    if candidate is None:return
    task=asyncio.create_task(shadow_compare(team,copy.deepcopy(body),candidate,t.data.copy(),response))
    _shadow_tasks.add(task)
    task.add_done_callback(_shadow_tasks.discard)

async def streaming(team,body,ranked,chaos,t,request):
    for index,p in enumerate(ranked):
        if not providers.breaker.acquire(p.name):continue
        for n in range(config.MAX_ATTEMPTS):
            rid=await reserve(team,body,p)
            if not rid:
                providers.breaker.release(p.name);t.finish(429)
                return error(429,"Team budget exceeded","budget_exceeded")
            started=time.perf_counter();gen=providers.stream(body,p,chaos)
            try:first=await anext(gen)
            except (ProviderError,StopAsyncIteration) as exc:
                await gen.aclose();await settle(rid,p,(0,0))
                status=exc.status if isinstance(exc,ProviderError) else 502
                t.attempt(p,status,started)
                if isinstance(exc,ProviderError) and not exc.retryable:
                    providers.breaker.release(p.name);break
                providers.breaker.fail(p.name)
                if n+1<config.MAX_ATTEMPTS:
                    await asyncio.sleep(.04*2**n)
                    if not providers.breaker.acquire(p.name):break
                continue
            except BaseException:
                await gen.aclose();await settle(rid,p,(0,0));providers.breaker.release(p.name);raise
            t.data.update(provider=p.name,model=p.model,fallback=index>0)
            async def send():
                u=None;output_chars=0;status=200
                try:
                    item=first
                    while True:
                        if item.get("usage"):u=providers.usage(item)
                        for choice in item.get("choices",[]):
                            output_chars+=len(dumps(choice.get("delta",{})))
                        if item.get("choices") or (body.get("stream_options") or {}).get("include_usage"):
                            yield "data: "+dumps(item)+"\n\n"
                        try:item=await anext(gen)
                        except StopAsyncIteration:break
                    providers.breaker.success(p.name)
                    yield "data: [DONE]\n\n"
                except ProviderError as exc:
                    status=exc.status;providers.breaker.fail(p.name)
                    yield "data: "+dumps({"error":{"message":"Upstream stream interrupted","code":"stream_interrupted"}})+"\n\n"
                    yield "data: [DONE]\n\n"
                except asyncio.CancelledError:
                    status=499;providers.breaker.release(p.name);raise
                finally:
                    await gen.aclose()
                    source="provider" if u is not None else "estimated"
                    u=u if u is not None else (max(1,len(dumps(body["messages"]))//4),max(1,output_chars//4))
                    t.attempt(p,status,started)
                    await asyncio.shield(settle(rid,p,u))
                    t.bill(p,u,source);t.finish(status)
            return StreamingResponse(send(),media_type="text/event-stream",headers={"X-Trace-Id":t.data["id"],"X-Provider":p.name,"Cache-Control":"no-cache","X-Accel-Buffering":"no"})
    t.finish(503);return error(503,"All providers unavailable","providers_unavailable")

@app.post("/v1/chat/completions")
async def chat(request:Request):
    request_start=time.perf_counter()
    auth=request.headers.get("authorization","")
    if not auth.lower().startswith("bearer "):return error(401,"API key required","invalid_api_key")
    team,rate_ok=await asyncio.to_thread(db.authenticate_and_rate,auth[7:].strip())
    if not team:return error(401,"Invalid API key","invalid_api_key")
    try:body=await request.json()
    except ValueError:return error(400,"Invalid JSON","invalid_request")
    if not isinstance(body,dict):return error(400,"Expected JSON object","invalid_request")
    t=RequestTrace(team,body);t.start=request_start
    def fail(status,msg,code):
        t.finish(status);return error(status,msg,code)
    if not rate_ok:return fail(429,"Per-key requests per minute exceeded","rate_limit_exceeded")
    try:
        if "prompt" in body:
            p=body.pop("prompt")
            rendered,ver=await asyncio.to_thread(db.render_prompt,p["name"],p.get("variables",{}),p.get("version"))
            body["messages"]=[{"role":"system","content":rendered}]+body.get("messages",[])
            t.data["prompt_version"]=ver
        if not isinstance(body.get("messages"),list) or not body["messages"] or not all(isinstance(m,dict) and m.get("role") in ("system","user","assistant","tool","developer") for m in body["messages"]):raise ValueError()
        max_tokens=int(body.get("max_completion_tokens",body.get("max_tokens",512)))
        if not 1<=max_tokens<=8192:raise ValueError()
        if "max_completion_tokens" in body:body["max_completion_tokens"]=max_tokens
        else:body["max_tokens"]=max_tokens
        if body.get("n",1)!=1:raise ValueError()
        schema=guards.schema_for(body)
    except Exception:return fail(400,"Invalid messages, prompt, max tokens, or JSON schema","invalid_request")
    clean,n=guards.redact(body);body=clean;t.data["redactions"]=n
    # Never send blocked topic to provider. Check complete messages, not raw secret logs.
    if guards.blocked(dumps(body["messages"]),json.loads(team["blocked_topics"])):return fail(400,"Content violates team blocked-topic policy","blocked_topic")
    chaos=None
    if config.EVAL_HOOKS:
        header=request.headers.get("x-tomato-chaos","")
        if header.startswith("fail-provider="):chaos=header.split("=",1)[1]
    ranked=providers.rank(team,body.get("model","auto"))
    if not ranked:return fail(503,"No LLM providers configured","providers_unavailable")
    ranked,variant=experiment_order(ranked,body.get("model","auto"),chaos,t.data["id"])
    if variant:t.data["ab_variant"]=variant
    entry=None
    # Bypass cache during chaos tests, and for context-sensitive calls.
    if not chaos and not variant and cache.eligible(body,n):
        try:
            t.data["cache_eligible"]=True
            hit,entry=await asyncio.to_thread(cache.lookup,team,body)
            if hit:
                rid=await asyncio.to_thread(db.reserve,team,0,0)
                if not rid:return fail(429,"Team budget exceeded","budget_exceeded")
                await asyncio.to_thread(db.settle,rid,0,0)
                hit=copy.deepcopy(hit);hit["id"]="chatcmpl-"+uid();hit["created"]=int(time.time());hit["usage"]={"prompt_tokens":0,"completion_tokens":0,"total_tokens":0}
                t.data.update(cache_hit=True,provider="cache",model=hit.get("model"));t.finish()
                return JSONResponse(hit,headers={"X-Cache":"HIT","X-Trace-Id":t.data["id"]})
        except Exception:
            # Cache failures do not take the gateway offline.
            entry=None
    if schema is not None:
        # Schema mode must buffer to validate before releasing any output.
        body["messages"]=body["messages"]+[{"role":"system","content":"Return only JSON matching this schema: "+dumps(schema)}]
    if body.get("stream") and schema is None:return await streaming(team,body,ranked,chaos,t,request)
    response,status=await nonstream(team,body,ranked,chaos,t)
    if not response:return fail(status,"Team budget exceeded" if status==429 else "All providers unavailable","budget_exceeded" if status==429 else "providers_unavailable")
    if schema is not None and not guards.validate(response["choices"][0]["message"].get("content"),schema):
        body["messages"]+= [{"role":"assistant","content":response["choices"][0]["message"].get("content") or ""},{"role":"user","content":"Repair the previous output: return only valid JSON satisfying the supplied schema."}]
        body,_=guards.redact(body)
        t.data["schema_repair"]=True
        response,status=await nonstream(team,body,ranked,chaos,t)
        if not response:return fail(status,"Schema repair unavailable","repair_failed")
        if not guards.validate(response["choices"][0]["message"].get("content"),schema):return fail(422,"Output does not satisfy JSON schema after repair","schema_validation_failed")
    response,_=guards.redact(response)
    if entry:
        try:await asyncio.to_thread(cache.insert,team,entry,response)
        except Exception:pass
    t.finish()
    schedule_shadow(team,body,ranked,chaos,t,response)
    headers={"X-Cache":"MISS","X-Trace-Id":t.data["id"],"X-Provider":str(t.data["provider"])}
    if body.get("stream"):
        async def buffered():
            for event in providers.chunks(response):
                if event.get("choices") or (body.get("stream_options") or {}).get("include_usage"):yield "data: "+dumps(event)+"\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(buffered(),media_type="text/event-stream",headers=headers)
    return JSONResponse(response,headers=headers)
