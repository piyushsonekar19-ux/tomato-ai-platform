"""Start a fully local offline demonstration without using paid model APIs."""
import os,sys,subprocess,secrets
os.environ.setdefault("ADMIN_TOKEN","local-admin")
os.environ.setdefault("DEMO_API_KEY","tom_local_demo")
os.environ.setdefault("ENABLE_EVAL_HOOKS","1")
os.environ.setdefault("MOCK_PROVIDERS","1")
os.environ.setdefault("GATEWAY_URL","http://127.0.0.1:8000")
os.environ.setdefault("EMBEDDING_BACKEND","hash")
print("Local MOCK demo at http://127.0.0.1:8000 — admin token: local-admin",flush=True)
subprocess.run([sys.executable,"-m","uvicorn","tomato.main:app","--port","8000"],check=True)
