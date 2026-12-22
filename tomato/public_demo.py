"""Anonymous, bounded evaluator experience. No admin permissions or credentials."""
import asyncio
import json
import math
import re
import threading
import time
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException
from . import agent, config
from .store import db

router = APIRouter(prefix="/api/demo", tags=["public demo"])
ORDER_IDS = ("TOM-1001", "TOM-1002", "TOM-1003", "TOM-1004")
LIMITS = (2, 12, 60)  # global: per UTC minute, day, month
_snapshot_lock = threading.Lock()
_snapshot = None
_snapshot_at = 0.0


def require_enabled():
    if not config.PUBLIC_DEMO:
        raise HTTPException(404, "Public demo disabled")


def number(value, default=0):
    try:
        n = float(value)
        return n if math.isfinite(n) and n >= 0 else default
    except (TypeError, ValueError):
        return default


def public_trace(row):
    # Never expose arbitrary provider payload, team identifiers, model arguments, text or keys.
    allowed = {p.name for p in config.providers()} | {"cache"}
    return {
        "id": row.get("id", "") if re.fullmatch(r"[a-f0-9]{32}", str(row.get("id", ""))) else "",
        "provider": row.get("provider") if row.get("provider") in allowed else "—",
        "route": row.get("route") if row.get("route") in ("cheapest", "fastest", "best_quality") else "—",
        "status": int(number(row.get("status"))),
        "latency_ms": round(number(row.get("latency_ms")), 1),
        "tokens": int(number(row.get("tokens"))),
        "cost_inr": number(row.get("cost_inr")),
        "cache_hit": bool(row.get("cache_hit")),
        "fallback": bool(row.get("fallback")),
    }


def quota_buckets(now):
    return ("minute:" + now.strftime("%Y%m%d%H%M"), "day:" + now.strftime("%Y%m%d"), "month:" + now.strftime("%Y%m"))


def reserve_run():
    """All counters checked/incremented atomically under one cross-process lock."""
    buckets = quota_buckets(datetime.now(timezone.utc))
    with db.tx(True) as c:
        db.lock(c, "public-demo-quota")
        for bucket, limit in zip(buckets, LIMITS):
            row = db.execute(c, "SELECT count FROM public_demo_limits WHERE bucket=?", (bucket,)).fetchone()
            if row and row["count"] >= limit:
                return False
        for bucket in buckets:
            db.execute(c, "INSERT INTO public_demo_limits VALUES (?,1) ON CONFLICT(bucket) DO UPDATE SET count=public_demo_limits.count+1", (bucket,))
        return True


def build_snapshot():
    # Bound reads. All platform telemetry is aggregated or reduced to a strict
    # allowlist of numeric/enum fields, with no tenant names or IDs.
    raw = db.all("SELECT data FROM traces WHERE created>? ORDER BY created DESC LIMIT 200", (time.time()-86400,))
    data = [json.loads(x["data"]) for x in raw]
    data = [x for x in data if x.get("kind") != "shadow"]
    safe = [public_trace(x) for x in data]
    latency = sorted(x["latency_ms"] for x in safe)
    percentile = lambda p: latency[max(0, math.ceil(len(latency)*p)-1)] if latency else 0
    spend = [{"provider": p, "requests": sum(x["provider"] == p for x in safe),
              "cost_inr": sum(x["cost_inr"] for x in safe if x["provider"] == p)}
             for p in ("gemini", "groq", "cache")]
    public_key = config.public_demo_key()
    team = db.authenticate(public_key) if public_key else None
    demo_traces = []
    if team:
        rows = db.all("SELECT data FROM traces WHERE team_id=? ORDER BY created DESC LIMIT 25", (team["id"],))
        demo_traces = [public_trace(json.loads(x["data"])) for x in rows]
    prompts = db.all("SELECT version,active FROM prompts WHERE name=? ORDER BY version LIMIT 50", ("refund_classifier",))
    # Only completed demo dataset runs; do not publish arbitrary templates, case inputs or outputs.
    evaluations = []
    for row in db.all("SELECT payload,result FROM eval_jobs WHERE status='complete' ORDER BY created DESC LIMIT 20"):
        payload = json.loads(row["payload"])
        if payload.get("prompt") != "refund_classifier" or payload.get("dataset_id") != "refund-demo":
            continue
        result = json.loads(row["result"] or "[]")
        if not isinstance(result, list):
            continue
        models = {p.model for p in config.providers()}
        for cell in result:
            if cell.get("model") in models and cell.get("version") in (1,2):
                evaluations.append({"version":cell["version"], "model":cell["model"],
                                    "accuracy":min(1,number(cell.get("accuracy"))),
                                    "latency_ms":round(number(cell.get("latency_ms")),1),
                                    "cost_inr":number(cell.get("cost_inr"))})
        if evaluations:
            break
    orders = db.all("SELECT id,amount,status,days,refunded FROM orders WHERE id IN (?,?,?,?) ORDER BY id", ORDER_IDS)
    buckets = quota_buckets(datetime.now(timezone.utc))
    counters = db.all("SELECT bucket,count FROM public_demo_limits WHERE bucket IN (?,?,?)", buckets)
    counts = {x["bucket"]:x["count"] for x in counters}
    return {
        "mode":"mock" if config.MOCK else "real",
        "providers":[{"name":p.name,"model":p.model} for p in config.providers() if p.key or config.MOCK],
        "metrics":{"requests":len(safe),"p50_ms":percentile(.5),"p95_ms":percentile(.95),
                   "error_rate":sum(x["status"]>=400 for x in safe)/max(1,len(safe)),
                   "cache_hit_rate":sum(x["cache_hit"] for x in safe)/max(1,sum(bool(x.get("cache_eligible")) for x in data)),
                   "cost_inr":sum(x["cost_inr"] for x in safe),"fallbacks":sum(x["fallback"] for x in safe),
                   "spend_by_provider":spend},
        "recent_traces":demo_traces,
        "prompt_versions":prompts,
        "eval_results":evaluations,
        "orders":orders,
        "demo_limits":{"per_minute":LIMITS[0],"per_day":LIMITS[1],"per_month":LIMITS[2],
                       "remaining_today":max(0,LIMITS[1]-counts.get(buckets[1],0)),
                       "remaining_month":max(0,LIMITS[2]-counts.get(buckets[2],0)),
                       "agent_available":bool(team),"budget_inr":team["budget_inr"] if team else 0},
    }


@router.get("/snapshot")
def snapshot():
    require_enabled()
    global _snapshot, _snapshot_at
    with _snapshot_lock:
        if _snapshot is None or time.monotonic()-_snapshot_at >= 15:
            _snapshot = build_snapshot()
            _snapshot_at = time.monotonic()
        return _snapshot


@router.post("/agent/{order_id}")
async def check_order(order_id: str):
    require_enabled()
    if order_id not in ORDER_IDS:
        raise HTTPException(400,"Choose one of the four fictional demo orders")
    key = config.public_demo_key()
    if not key or not await asyncio.to_thread(db.authenticate,key):
        raise HTTPException(503,"Public demo agent is unavailable")
    if not await asyncio.to_thread(reserve_run):
        raise HTTPException(429,"Shared demo limit reached. Please try again later.")
    # Fixed server-authored input; arbitrary prompts, confirmations or tool
    # definitions cannot be supplied through this endpoint.
    try:
        result = await agent.run("Check refund eligibility for order "+order_id+". Do not issue a refund.", key, read_only=True)
    except Exception:
        raise HTTPException(502,"Demo agent could not complete the request") from None
    if result.get("error"):
        raise HTTPException(429 if result["error"]==429 else 502,"Gateway could not complete the demo request")
    events=[]
    for event in result.get("events",[]):
        row=event.get("result",{})
        if event.get("tool")=="get_order" and row.get("id") in ORDER_IDS:
            events.append({"tool":"get_order","result":{k:row[k] for k in ("id","amount","status","days","refunded")}})
        else:
            events.append({"tool":"read_only","result":{"status":"No mutation performed"}})
    return {"answer":result.get("answer",""),"events":events,
            "trace_ids":[x for x in result.get("trace_ids",[]) if re.fullmatch(r"[a-f0-9]{32}",x)],
            "read_only":True}
