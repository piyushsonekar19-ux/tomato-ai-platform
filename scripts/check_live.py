"""Smoke-test the actual submitted gateway, never prints API keys."""
import argparse,httpx
p=argparse.ArgumentParser();p.add_argument("url");args=p.parse_args()
with httpx.Client(base_url=args.url.rstrip("/"),timeout=90,trust_env=False) as c:
    r=c.get("/api/eval/providers");r.raise_for_status();ps=r.json()["providers"];assert len(ps)>=2,ps
    r=c.post("/api/eval/team",json={"rpm":20,"budget_inr":20});r.raise_for_status()
    key=r.json()["api_key"]
    h={"Authorization":"Bearer "+key}
    body={"model":"auto","messages":[{"role":"user","content":"What is the capital of France?"}],"max_tokens":64,"temperature":0}
    r=c.post("/v1/chat/completions",headers=h,json=body);r.raise_for_status()
    print("Completion:",r.json()["choices"][0]["message"]["content"])
    for provider in ps:
        r=c.post("/v1/chat/completions",headers={**h,"X-Tomato-Chaos":"fail-provider="+provider},json=body);r.raise_for_status()
        print("Chaos",provider,"=>",r.headers.get("X-Provider"))
        assert r.headers.get("X-Provider")!=provider
    with c.stream("POST","/v1/chat/completions",headers=h,json={**body,"stream":True,"stream_options":{"include_usage":True}}) as r:
        r.raise_for_status();lines=list(r.iter_lines());assert "data: [DONE]" in lines
    print("Live SSE succeeded.")
