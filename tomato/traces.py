"""Trace enqueue is best effort, decoupled from data-plane response."""
import asyncio, json, logging, queue, threading, time
from .store import db,dumps
from . import config

log=logging.getLogger("tomato")
pending=queue.Queue(maxsize=10000)
started=False
def submit(trace):
    try:pending.put_nowait(trace)
    except queue.Full:log.warning("Trace queue full; dropped trace %s",trace["id"])

def ship():
    redis_client=None
    if config.REDIS_URL:
        import redis
        redis_client=redis.Redis.from_url(config.REDIS_URL,socket_timeout=2)
    while True:
        trace=pending.get()
        try:
            if redis_client:
                try:
                    redis_client.xadd("tomato:traces",{"payload":dumps(trace)})
                    continue
                except Exception:log.warning("Redis trace queue unavailable; using durable DB queue")
            db.write("INSERT INTO trace_queue VALUES (?,?,?) ON CONFLICT(id) DO NOTHING",(trace["id"],dumps(trace),time.time()))
        except Exception:log.exception("Trace export failed for %s",trace["id"])
        finally:pending.task_done()

def start():
    global started
    if not started:
        started=True;threading.Thread(target=ship,daemon=True).start()

def persist(trace):
    db.write("INSERT INTO traces VALUES (?,?,?,?) ON CONFLICT(id) DO NOTHING",(trace["id"],trace["team_id"],dumps(trace),trace["created"]))
