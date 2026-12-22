"""Reference app: no provider SDK imports. All model calls go through the gateway."""
import json
import httpx
from . import config
from .store import db,dumps

TOOLS=[
    {"type":"function","function":{"name":"get_order","description":"Fetch a mock order's state. Call before considering refund.","parameters":{"type":"object","properties":{"order_id":{"type":"string"}},"required":["order_id"]}}},
    {"type":"function","function":{"name":"issue_refund","description":"Issue mock refund if order meets eligibility: cancelled or delivered within 7 days and not already refunded. Requires explicit customer refund request.","parameters":{"type":"object","properties":{"order_id":{"type":"string"}},"required":["order_id"]}}},
]

def tool(name,args,allowed,seen):
    order_id=str(args.get("order_id","")).upper()
    if name=="get_order":
        row=db.one("SELECT * FROM orders WHERE id=?",(order_id,))
        if row:seen.add(order_id)
        return row or {"error":"Order not found"}
    if name=="issue_refund":
        if not allowed or order_id not in seen:return {"error":"Explicit refund request and order lookup required"}
        with db.tx(True) as c:
            db.lock(c,"order:"+order_id)
            row=db.execute(c,"SELECT * FROM orders WHERE id=?",(order_id,)).fetchone()
            if not row:return {"error":"Order not found"}
            if row["refunded"]:return {"status":"already_refunded","order_id":order_id}
            if row["status"]!="cancelled" and not (row["status"]=="delivered" and row["days"]<=7):return {"status":"ineligible","order_id":order_id}
            db.execute(c,"UPDATE orders SET refunded=1 WHERE id=?",(order_id,))
            return {"status":"refunded","order_id":order_id,"amount_inr":row["amount"]}
    return {"error":"Unknown tool"}

async def run(message,key,confirm=False,read_only=False):
    messages=[{"role":"system","content":"You are Tomato's refund agent. Use tools, never invent order details or claim success without a tool result. Customers must explicitly request a refund and authorize it in the UI. A cancelled order or a delivered order within 7 days may be refunded once. If unavailable, explain. After issuing a refund, summarize and stop."},{"role":"user","content":message}]
    if read_only:
        messages[0]["content"]="You are Tomato's demo refund eligibility agent. Use get_order to inspect the fictional order. Explain whether the order is eligible based on cancellation, delivery within 7 days, and not already refunded. This is a read-only demo; never issue or claim to issue a refund."
    events=[]; trace_ids=[];seen=set()
    allowed=not read_only and confirm and "refund" in message.lower()
    tools=TOOLS[:1] if read_only else TOOLS
    async with httpx.AsyncClient(timeout=90,trust_env=False) as client:
        for _ in range(5):
            response=await client.post(config.GATEWAY_URL.rstrip("/")+"/v1/chat/completions",headers={"Authorization":"Bearer "+key},json={"model":"auto","messages":messages,"tools":tools,"temperature":0,"max_tokens":512})
            if response.headers.get("X-Trace-Id"):trace_ids.append(response.headers["X-Trace-Id"])
            if response.status_code!=200:return {"answer":"Gateway could not complete the request.","events":events,"trace_ids":trace_ids,"error":response.status_code}
            msg=response.json()["choices"][0]["message"]
            # Preserve only OpenAI message fields.
            msg={k:v for k,v in msg.items() if k in ("role","content","tool_calls")}
            if not msg.get("tool_calls"):return {"answer":msg.get("content") or "No answer","events":events,"trace_ids":trace_ids}
            messages.append(msg)
            for call in msg["tool_calls"]:
                name=call["function"]["name"]
                try:args=json.loads(call["function"]["arguments"])
                except (ValueError,TypeError):args={}
                result={"error":"Public demo is read-only"} if read_only and name!="get_order" else tool(name,args,allowed,seen)
                events.append({"tool":name,"result":result})
                messages.append({"role":"tool","tool_call_id":call["id"],"content":dumps(result)})
                if result.get("status") in ("refunded","already_refunded"):
                    # Still let the gateway summarize on the next iteration.
                    allowed=False
        return {"answer":"Tool iteration limit reached.","events":events,"trace_ids":trace_ids}
