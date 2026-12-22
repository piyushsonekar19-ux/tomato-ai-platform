"""Embedding cache with explicit safety gates and tenant/scoped lookup."""
import hashlib, math, re, json, time, threading, os
import httpx
from .store import db,dumps,uid
from . import config
_model=None
_model_lock=threading.Lock()

def normalize(text):
    return " ".join(re.findall(r"\w+",text.lower()))

def embedding(text):
    if config.EMBEDDING_BACKEND=="gemini":
        # Keep credentials in an HTTP header, not in URLs or logs.
        api_key=os.getenv("GEMINI_API_KEY","")
        if not api_key:raise RuntimeError("Gemini embedding credential not configured")
        with httpx.Client(timeout=8,trust_env=False) as client:
            response=client.post(
                config.GEMINI_EMBEDDING_BASE_URL.rstrip("/")+"/models/"+config.GEMINI_EMBEDDING_MODEL+":embedContent",
                headers={"x-goog-api-key":api_key},
                json={"content":{"parts":[{"text":text}]},"taskType":"SEMANTIC_SIMILARITY","outputDimensionality":768})
            response.raise_for_status()
            values=response.json()["embedding"]["values"]
        norm=math.sqrt(sum(v*v for v in values))
        if not norm or len(values)!=768:raise ValueError("Invalid embedding")
        return [v/norm for v in values]
    if config.EMBEDDING_BACKEND=="sentence-transformers":
        global _model
        with _model_lock:
            if _model is None:
                from sentence_transformers import SentenceTransformer
                _model=SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")
            return _model.encode(text,normalize_embeddings=True).tolist()
    # Offline deterministic 384-dimensional feature embedding for local tests.
    vec=[0.0]*384
    words=normalize(text).split()
    for token in words + [a+" "+b for a,b in zip(words,words[1:])]:
        h=int.from_bytes(hashlib.blake2b(token.encode(),digest_size=8).digest(),"big")
        vec[h%384]+=1 if h&1 else -1
    norm=math.sqrt(sum(x*x for x in vec)) or 1
    return [x/norm for x in vec]

def eligible(body,redactions):
    messages=body.get("messages",[])
    if redactions or body.get("tools") or body.get("response_format") or body.get("stream") or body.get("temperature",0)>0.2 or len(messages)!=1:return False
    if messages[0].get("role")!="user" or not isinstance(messages[0].get("content"),str):return False
    text=messages[0]["content"]
    # Opt out for likely dynamic, personal, financial or identifier-specific prompts.
    return not re.search(r"\d|\b(my|mine|our|today|current|latest|now|order|refund|price|account|balance|password|phone|email|not|never|without|no)\b",text,re.I)

def scope(body,policy):
    params={k:v for k,v in body.items() if k not in ("messages","stream","stream_options")}
    return hashlib.sha256(dumps([config.EMBEDDING_BACKEND,config.GEMINI_EMBEDDING_MODEL if config.EMBEDDING_BACKEND=="gemini" else "",policy,params]).encode()).hexdigest()

def critical(text):
    # Require the same ordered meaningful tokens; allows word order/paraphrase via stop-word variation,
    # but prevents semantic-near queries with changed subjects or negation.
    stop={"a","an","the","is","are","what","please","can","you","tell","me","about","explain","define","of"}
    return tuple(word for word in normalize(text).split() if word not in stop)

def lookup(team,body):
    text=body["messages"][0]["content"]; s=scope(body,team["policy"])
    best=None; score=0
    rows=db.all("SELECT text,vector,response FROM cache WHERE team_id=? AND scope=? AND expires>? ORDER BY created DESC LIMIT 500",(team["id"],s,time.time()))
    # Exact text hits avoid the remote embedding call and remain tenant scoped.
    for r in rows:
        if text==r["text"]:return json.loads(r["response"]),None
    vector=embedding(text)
    for r in rows:
        if critical(text)!=critical(r["text"]):continue
        similarity=sum(a*b for a,b in zip(vector,json.loads(r["vector"])))
        if similarity>=team["cache_threshold"] and similarity>score:best=json.loads(r["response"]);score=similarity
    return best,(s,text,vector)

def insert(team,entry,response):
    if team["cache_ttl"]<=0:return
    s,text,vector=entry;now=time.time()
    with db.tx(True) as c:
        db.execute(c,"DELETE FROM cache WHERE expires<?",(now,))
        db.execute(c,"INSERT INTO cache VALUES (?,?,?,?,?,?,?,?)",(uid(),team["id"],s,text,dumps(vector),dumps(response),now+team["cache_ttl"],now))
