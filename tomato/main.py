"""Single-public-URL deployment option. Mount separate ASGI apps at their native paths."""
from contextlib import asynccontextmanager
import asyncio
from fastapi import FastAPI
from .gateway import app as gateway
from .control import app as control
from .worker import loop
from .store import db
from . import traces,config

@asynccontextmanager
async def lifespan(app):
    await asyncio.to_thread(db.init)
    traces.start()
    task=asyncio.create_task(loop())
    yield
    task.cancel()
    await asyncio.gather(task,return_exceptions=True)

app=FastAPI(title="Tomato AI Platform",lifespan=lifespan)
# Gateway native paths are copied so exact test-hook paths are retained.
for route in gateway.routes:
    if getattr(route,"path","").startswith(("/v1/","/api/eval/")):
        app.router.routes.append(route)
app.mount("/",control)
