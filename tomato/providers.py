"""Provider transport and thread-safe circuit breaker."""
import asyncio,json,time,threading,uuid
from dataclasses import dataclass
import httpx
from . import config

class ProviderError(Exception):
    def __init__(self,status,message="Provider failed"):
        self.status=status
        super().__init__(message)
    @property
    def retryable(self):return self.status in (408,429,502,503,504) or self.status>=500

@dataclass
class State:
    failures:int=0
    open_until:float=0
    probe:bool=False

class Breaker:
    def __init__(self):
        self.states={};self.lock=threading.Lock()
    def acquire(self,name):
        with self.lock:
            s=self.states.setdefault(name,State())
            if not s.open_until:return True
            if time.monotonic()<s.open_until or s.probe:return False
            s.probe=True;return True
    def success(self,name):
        with self.lock:self.states[name]=State()
    def fail(self,name):
        with self.lock:
            s=self.states.setdefault(name,State());s.failures+=1
            if s.probe or s.failures>=config.CIRCUIT_THRESHOLD:
                s.open_until=time.monotonic()+config.CIRCUIT_COOLDOWN
            s.probe=False
    def release(self,name):
        with self.lock:self.states.setdefault(name,State()).probe=False
    def snapshot(self):
        with self.lock:
            return {k:{"failures":v.failures,"state":"open" if v.open_until>time.monotonic() else "half-open" if v.open_until else "closed"} for k,v in self.states.items()}
breaker=Breaker()
_client=None

def client():
    global _client
    if _client is None:
        _client=httpx.AsyncClient(trust_env=False,timeout=httpx.Timeout(config.HTTP_TIMEOUT,connect=5),limits=httpx.Limits(max_connections=150,max_keepalive_connections=50))
    return _client

def rank(team,model):
    ps=[p for p in config.providers() if p.key or config.MOCK]
    policy=team["policy"]
    score=lambda p: (p.input_usd+p.output_usd if policy=="cheapest" else p.speed if policy=="fastest" else p.quality)
    return sorted(ps,key=lambda p:(0 if model==p.model or model==p.name else 1,score(p)))

def payload(body,p,stream):
    allowed={"messages","temperature","top_p","max_tokens","max_completion_tokens","tools","tool_choice","stop","seed","frequency_penalty","presence_penalty","response_format"}
    data={k:v for k,v in body.items() if k in allowed}
    data.update(model=p.model,stream=stream)
    # Schema is enforced gateway-side. JSON-object mode is more portable.
    if (data.get("response_format") or {}).get("type")=="json_schema":
        data["response_format"]={"type":"json_object"}
    if stream:data["stream_options"]={"include_usage":True}
    return data

def mock_response(body,p):
    """Only enabled explicitly in offline integration tests."""
    last=body["messages"][-1]; request=str(last.get("content","")); tool=None
    if body.get("tools") and last["role"]=="user":
        import re
        order=re.search(r"TOM-\d{4}",request,re.I)
        if order:
            tool=[{"id":"call_"+uuid.uuid4().hex[:8],"type":"function","function":{"name":"get_order","arguments":json.dumps({"order_id":order.group().upper()})}}]
    if any(t.get("function",{}).get("name")=="issue_refund" for t in body.get("tools",[])) and last["role"]=="tool":
        try: order=json.loads(request)
        except ValueError:order={}
        if order.get("refunded")==0 and (order.get("status")=="cancelled" or order.get("days",999)<=7):
            tool=[{"id":"call_"+uuid.uuid4().hex[:8],"type":"function","function":{"name":"issue_refund","arguments":json.dumps({"order_id":order.get("id")})}}]
    content="Mock provider response."
    if last["role"]=="tool":content="Order checked. "+request
    elif body.get("response_format"):content='{"answer":"ok"}'
    elif "eligible" in request.lower():content="ineligible" if any(x in request.lower() for x in ["45 days","already refunded"]) else "eligible"
    elif "capital" in request.lower():content="Paris" if "france" in request.lower() else "Unknown"
    msg={"role":"assistant","content":None if tool else content}
    if tool:msg["tool_calls"]=tool
    return {"id":"chatcmpl-"+uuid.uuid4().hex,"object":"chat.completion","created":int(time.time()),"model":p.model,"choices":[{"index":0,"message":msg,"finish_reason":"tool_calls" if tool else "stop"}],"usage":{"prompt_tokens":20,"completion_tokens":10,"total_tokens":30}}

async def complete(body,p,chaos):
    if p.name==chaos:raise ProviderError(503,"Injected outage")
    if config.MOCK:return mock_response(body,p)
    try:
        r=await client().post(p.url.rstrip("/")+"/chat/completions",json=payload(body,p,False),headers={"Authorization":"Bearer "+p.key})
        if r.status_code>=400:raise ProviderError(r.status_code)
        result=r.json()
        if not result.get("choices"):raise ProviderError(502,"Missing completion")
        return result
    except (httpx.TimeoutException,httpx.TransportError):raise ProviderError(504) from None
    except ValueError:raise ProviderError(502) from None

def chunks(response):
    for choice in response["choices"]:
        msg=choice["message"]; base={"id":response["id"],"object":"chat.completion.chunk","created":response["created"],"model":response["model"]}
        yield {**base,"choices":[{"index":choice["index"],"delta":msg,"finish_reason":None}]}
        yield {**base,"choices":[{"index":choice["index"],"delta":{},"finish_reason":choice["finish_reason"]}]}
    yield {**base,"choices":[],"usage":response.get("usage")}

async def stream(body,p,chaos):
    if p.name==chaos:raise ProviderError(503,"Injected outage")
    if config.MOCK:
        for item in chunks(mock_response(body,p)):
            yield item
            await asyncio.sleep(.001)
        return
    try:
        async with client().stream("POST",p.url.rstrip("/")+"/chat/completions",json=payload(body,p,True),headers={"Authorization":"Bearer "+p.key}) as r:
            if r.status_code>=400:raise ProviderError(r.status_code)
            async for line in r.aiter_lines():
                if not line.startswith("data:"):continue
                data=line[5:].strip()
                if data=="[DONE]":return
                if data:
                    event=json.loads(data)
                    if event.get("error"):raise ProviderError(502)
                    # Groq may return usage in x_groq metadata.
                    if not event.get("usage") and (event.get("x_groq") or {}).get("usage"):
                        event["usage"]=event["x_groq"]["usage"]
                    yield event
    except (httpx.TimeoutException,httpx.TransportError):raise ProviderError(504) from None
    except ValueError:raise ProviderError(502) from None

def usage(result):
    u=result.get("usage") or {}
    return int(u.get("prompt_tokens",0) or 0),int(u.get("completion_tokens",0) or 0)

def cost(p,i,o):
    return config.USD_INR*(p.input_usd*i+p.output_usd*o)/1_000_000
