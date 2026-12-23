import asyncio,json,unittest,os
from unittest.mock import patch
import httpx
from tomato import providers,guards,cache,config,gateway

class Components(unittest.TestCase):
    def test_redaction_unicode(self):
        text="फोन ९८७६५ ४३२१०, ईमेल user@example.org, आधार १२३४ ५६७८ ९०१२, PAN ABCDE1234F"
        clean,n=guards.redact(text);self.assertEqual(n,4)
        for label in ("PHONE","EMAIL","AADHAAR","PAN"):self.assertIn("["+label+"_REDACTED]",clean)
    def test_cache_context_gate(self):
        self.assertNotEqual(cache.critical("Does a cat eat a dog?"),cache.critical("Does a dog eat a cat?"))
        self.assertFalse(cache.eligible({"messages":[{"role":"user","content":"What is my account balance?"}]},0))
    def test_cache_ttl_default_and_expiry(self):
        from tomato.store import DB
        test_db=DB("sqlite:///:memory:")
        test_db.init()
        _,key=test_db.create_team({})
        team=test_db.authenticate(key)
        self.assertEqual(team["cache_ttl"],3600)
        for ttl in (600,0):
            _,override=test_db.create_team({"cache_ttl":ttl})
            self.assertEqual(test_db.authenticate(override)["cache_ttl"],ttl)
        body={"model":"auto","messages":[{"role":"user","content":"Explain gravity"}]}
        response={"choices":[{"message":{"content":"Gravity attracts mass."}}]}
        with patch.object(cache,"db",test_db),patch.object(cache,"embedding",return_value=[1.0]),patch.object(cache.time,"time",return_value=1000):
            entry=(cache.scope(body,team["policy"]),"Explain gravity",[1.0])
            cache.insert(team,entry,response)
            self.assertEqual(test_db.one("SELECT expires FROM cache WHERE team_id=?",(team["id"],))["expires"],4600)
            self.assertEqual(cache.lookup(team,body)[0],response)
            with patch.object(cache.time,"time",return_value=4599):
                self.assertEqual(cache.lookup(team,body)[0],response)
            with patch.object(cache.time,"time",return_value=4600):
                self.assertIsNone(cache.lookup(team,body)[0])
    def test_breaker(self):
        b=providers.Breaker()
        with patch.object(config,"CIRCUIT_THRESHOLD",2),patch.object(config,"CIRCUIT_COOLDOWN",0):
            self.assertTrue(b.acquire("gemini"));b.fail("gemini");b.fail("gemini")
            self.assertTrue(b.acquire("gemini"));self.assertFalse(b.acquire("gemini"))
            b.success("gemini");self.assertTrue(b.acquire("gemini"))
    def test_gemini_embeddings_transport(self):
        # A simulated HTTP response proves request format and vector normalization;
        # this test does not call a live Gemini API.
        original=httpx.Client
        def handler(request):
            self.assertTrue(request.url.path.endswith(":embedContent"))
            self.assertEqual(request.headers["x-goog-api-key"],"test-secret")
            data=json.loads(request.content)
            self.assertEqual(data["outputDimensionality"],768)
            self.assertEqual(data["taskType"],"SEMANTIC_SIMILARITY")
            return httpx.Response(200,json={"embedding":{"values":[3.0,4.0]+[0.0]*766}})
        with patch.dict(os.environ,{"GEMINI_API_KEY":"test-secret"}),patch.object(config,"EMBEDDING_BACKEND","gemini"),patch.object(cache.httpx,"Client",side_effect=lambda **kwargs:original(transport=httpx.MockTransport(handler),**kwargs)):
            vector=cache.embedding("How does gravity work?")
            self.assertAlmostEqual(vector[0],.6)
            self.assertAlmostEqual(vector[1],.8)
            self.assertAlmostEqual(sum(x*x for x in vector),1)
    def test_ab_routing(self):
        ranked=config.providers()
        with patch.object(config,"AB_PERCENT",100):
            r,v=gateway.experiment_order(ranked,"auto",None,"01234567")
            self.assertEqual(v,"candidate");self.assertEqual(r[0].name,ranked[1].name)
            self.assertIsNone(gateway.experiment_order(ranked,ranked[0].model,None,"01234567")[1])
            self.assertIsNone(gateway.experiment_order(ranked,"auto","gemini","01234567")[1])
    def test_provider_payload(self):
        for provider in config.providers():
            body={"messages":[{"role":"user","content":"Hello"}],"max_tokens":42}
            data=providers.payload(body,provider,True)
            self.assertEqual(data["max_tokens"],42)
            self.assertTrue(data["stream_options"]["include_usage"])
            self.assertTrue(data["stream"])
    def test_http_adapter(self):
        async def check():
            p=config.Provider("test","test-model","https://provider.test/v1","secret",.1,.4,1,1)
            def handler(r):
                body=json.loads(r.content)
                self.assertEqual(r.headers["authorization"],"Bearer secret")
                self.assertEqual(body["model"],p.model)
                if body["stream"]:
                    self.assertTrue(body["stream_options"]["include_usage"])
                    event={"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","function":{"name":"get_order","arguments":"{}"}}]}}]}
                    return httpx.Response(200,content=("data: "+json.dumps(event)+"\n\ndata: [DONE]\n\n").encode())
                return httpx.Response(200,json={"choices":[{"message":{"role":"assistant","content":"hello"}}],"usage":{"prompt_tokens":3,"completion_tokens":1}})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler),trust_env=False) as c:
                with patch.object(providers,"_client",c),patch.object(config,"MOCK",False):
                    req={"messages":[{"role":"user","content":"Hello"}],"tools":[{"type":"function","function":{"name":"get_order"}}]}
                    r=await providers.complete(req,p,None);self.assertEqual(providers.usage(r),(3,1))
                    events=[e async for e in providers.stream(req,p,None)]
                    self.assertIn("tool_calls",events[0]["choices"][0]["delta"])
        asyncio.run(check())
    def test_public_demo_quota_atomic(self):
        from tomato import public_demo
        from tomato.store import DB
        from concurrent.futures import ThreadPoolExecutor
        from datetime import datetime,timezone
        test_db=DB("sqlite:///:memory:")
        test_db.write("CREATE TABLE public_demo_limits (bucket TEXT PRIMARY KEY, count INTEGER NOT NULL)")
        clock=datetime(2026,12,22,12,0,tzinfo=timezone.utc)
        with patch.object(public_demo,"db",test_db),patch.object(public_demo,"datetime") as dt:
            dt.now.return_value=clock
            with ThreadPoolExecutor(max_workers=10) as pool:
                results=list(pool.map(lambda _:public_demo.reserve_run(),range(10)))
            self.assertEqual(sum(results),2)
            dt.now.return_value=clock.replace(minute=1)
            self.assertTrue(public_demo.reserve_run())
            day=public_demo.quota_buckets(clock)[1]
            test_db.write("UPDATE public_demo_limits SET count=? WHERE bucket=?",(12,day))
            self.assertFalse(public_demo.reserve_run())
            dt.now.return_value=clock.replace(day=23)
            self.assertTrue(public_demo.reserve_run())
            month=public_demo.quota_buckets(clock)[2]
            test_db.write("UPDATE public_demo_limits SET count=? WHERE bucket=?",(60,month))
            self.assertFalse(public_demo.reserve_run())
if __name__=="__main__":unittest.main()
