import os, hmac, hashlib
from dataclasses import dataclass

def flag(name, default=False):
    return os.getenv(name, "1" if default else "0").lower() in {"1", "true", "yes"}

@dataclass(frozen=True)
class Provider:
    name: str
    model: str
    url: str
    key: str
    input_usd: float
    output_usd: float
    speed: int
    quality: int

def providers():
    return [
        Provider("gemini", os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
                 os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai"),
                 os.getenv("GEMINI_API_KEY", ""), float(os.getenv("GEMINI_INPUT_USD", ".30")), float(os.getenv("GEMINI_OUTPUT_USD", "2.50")), 2, 1),
        Provider("groq", os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
                 os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1"),
                 os.getenv("GROQ_API_KEY", ""), float(os.getenv("GROQ_INPUT_USD", ".33")), float(os.getenv("GROQ_OUTPUT_USD", ".71")), 1, 2),
    ]

USD_INR = float(os.getenv("USD_INR", "85"))
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./tomato.db")
REDIS_URL = os.getenv("REDIS_URL", "")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
EVAL_HOOKS = flag("ENABLE_EVAL_HOOKS")
MOCK = flag("MOCK_PROVIDERS")
HTTP_TIMEOUT = float(os.getenv("PROVIDER_TIMEOUT", "25"))
MAX_ATTEMPTS = int(os.getenv("MAX_ATTEMPTS", "2"))
CIRCUIT_THRESHOLD = int(os.getenv("CIRCUIT_THRESHOLD", "3"))
CIRCUIT_COOLDOWN = float(os.getenv("CIRCUIT_COOLDOWN", "30"))
GATEWAY_URL = os.getenv("GATEWAY_URL", "http://127.0.0.1:8000")
DEMO_KEY = os.getenv("DEMO_API_KEY", "")
PUBLIC_DEMO = flag("PUBLIC_DEMO_ENABLED", EVAL_HOOKS)

def public_demo_key():
    """Derive a separate server-only key; never disclose it to the browser."""
    if not PUBLIC_DEMO or not DEMO_KEY:
        return ""
    return "tom_public_" + hmac.new(DEMO_KEY.encode(), b"tomato-public-demo-v1", hashlib.sha256).hexdigest()

EMBEDDING_BACKEND = os.getenv("EMBEDDING_BACKEND", "hash")

GEMINI_EMBEDDING_MODEL = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
GEMINI_EMBEDDING_BASE_URL = os.getenv("GEMINI_EMBEDDING_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

# Off by default: opt-in experiments consume real provider quota and budgets.
AB_PERCENT = max(0,min(100,int(os.getenv("AB_PERCENT","0"))))
SHADOW_PERCENT = max(0,min(100,int(os.getenv("SHADOW_PERCENT","0"))))
