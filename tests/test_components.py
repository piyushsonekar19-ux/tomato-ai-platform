import asyncio,json,unittest
from unittest.mock import patch
import httpx
from tomato import providers,guards,cache,config

class Components(unittest.TestCase):
    def test_redaction_unicode(self):
        text="फोन ९८७६५ ४३२१०, ईमेल user@example.org, आधार १२३४ ५६७८ ९०१२, PAN ABCDE1234F"
        clean,n=guards.redact(text);self.assertEqual(n,4)
        for label in ("PHONE","EMAIL","AADHAAR","PAN"):self.assertIn("["+label+"_REDACTED]",clean)
    def test_cache_context_gate(self):
        self.assertNotEqual(cache.critical("Does a cat eat a dog?"),cache.critical("Does a dog eat a cat?"))
        self.assertFalse(cache.eligible({"messages":[{"role":"user","content":"What is my account balance?"}]},0))
    def test_breaker(self):
        b=providers.Breaker()
        with patch.object(config,"CIRCUIT_THRESHOLD",2),patch.object(config,"CIRCUIT_COOLDOWN",0):
            self.assertTrue(b.acquire("gemini"));b.fail("gemini");b.fail("gemini")
            self.assertTrue(b.acquire("gemini"));self.assertFalse(b.acquire("gemini"))
            b.success("gemini");self.assertTrue(b.acquire("gemini"))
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
if __name__=="__main__":unittest.main()
