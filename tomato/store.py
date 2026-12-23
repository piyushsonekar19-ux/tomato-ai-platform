"""Transactional control data, budget reservations, cache and trace persistence."""
import contextlib, hashlib, json, secrets, sqlite3, time, uuid, threading
from datetime import datetime, timezone
from . import config

def uid():
    return uuid.uuid4().hex

def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def month():
    return datetime.now(timezone.utc).strftime("%Y-%m")

def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS teams (id TEXT PRIMARY KEY, name TEXT NOT NULL, rpm INTEGER NOT NULL, budget_inr DOUBLE PRECISION NOT NULL, token_budget BIGINT NOT NULL, policy TEXT NOT NULL, blocked_topics TEXT NOT NULL, cache_ttl INTEGER NOT NULL, cache_threshold DOUBLE PRECISION NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS api_keys (id TEXT PRIMARY KEY, team_id TEXT NOT NULL REFERENCES teams(id), hash TEXT UNIQUE NOT NULL, prefix TEXT NOT NULL, active INTEGER NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS limits (key_id TEXT NOT NULL, minute BIGINT NOT NULL, count INTEGER NOT NULL, PRIMARY KEY(key_id, minute));
CREATE INDEX IF NOT EXISTS limits_minute ON limits(minute);
CREATE TABLE IF NOT EXISTS usage (team_id TEXT NOT NULL, period TEXT NOT NULL, tokens BIGINT NOT NULL, inr DOUBLE PRECISION NOT NULL, reserved_tokens BIGINT NOT NULL, reserved_inr DOUBLE PRECISION NOT NULL, PRIMARY KEY(team_id, period));
CREATE TABLE IF NOT EXISTS reservations (id TEXT PRIMARY KEY, team_id TEXT NOT NULL, period TEXT NOT NULL, tokens BIGINT NOT NULL, inr DOUBLE PRECISION NOT NULL, expires DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS cache (id TEXT PRIMARY KEY, team_id TEXT NOT NULL, scope TEXT NOT NULL, text TEXT NOT NULL, vector TEXT NOT NULL, response TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS cache_scope ON cache(team_id,scope,expires);
CREATE TABLE IF NOT EXISTS traces (id TEXT PRIMARY KEY, team_id TEXT NOT NULL, data TEXT NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS trace_team ON traces(team_id, created);
CREATE TABLE IF NOT EXISTS trace_queue (id TEXT PRIMARY KEY, payload TEXT NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS prompts (name TEXT NOT NULL, version INTEGER NOT NULL, template TEXT NOT NULL, active INTEGER NOT NULL, created DOUBLE PRECISION NOT NULL, PRIMARY KEY(name,version));
CREATE TABLE IF NOT EXISTS datasets (id TEXT PRIMARY KEY, name TEXT NOT NULL, cases TEXT NOT NULL, created DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS eval_jobs (id TEXT PRIMARY KEY, payload TEXT NOT NULL, status TEXT NOT NULL, result TEXT, created DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS public_demo_limits (bucket TEXT PRIMARY KEY, count INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS orders (id TEXT PRIMARY KEY, item TEXT NOT NULL, amount DOUBLE PRECISION NOT NULL, status TEXT NOT NULL, days INTEGER NOT NULL, refunded INTEGER NOT NULL);
"""

class DB:
    def __init__(self, url):
        self.url = url
        self.pg = url.startswith(("postgresql://","postgres://"))
        self._sqlite = None
        self._mutex = threading.RLock()
        self._pool = None
    def connect(self):
        if self.pg:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            with self._mutex:
                if self._pool is None:
                    self._pool=ConnectionPool(self.url,min_size=2,max_size=20,kwargs={"row_factory":dict_row},open=True)
            return self._pool.getconn()
        if self._sqlite is None:
            c=sqlite3.connect(self.url.removeprefix("sqlite:///"),timeout=10,check_same_thread=False)
            c.row_factory=sqlite3.Row
            c.execute("PRAGMA busy_timeout=10000")
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            self._sqlite=c
        return self._sqlite
    def execute(self,c,sql,args=()):
        return c.execute(sql.replace("?", "%s") if self.pg else sql,args)
    @contextlib.contextmanager
    def tx(self, immediate=False):
        # Local SQLite uses one connection and short serialized transactions. In
        # Postgres each request borrows its own pooled connection.
        lock=contextlib.nullcontext() if self.pg else self._mutex
        with lock:
            c=self.connect()
            try:
                if immediate and not self.pg:c.execute("BEGIN IMMEDIATE")
                yield c
                c.commit()
            except BaseException:
                c.rollback()
                raise
            finally:
                if self.pg:self._pool.putconn(c)
    def all(self,sql,args=()):
        with self.tx() as c:return [dict(r) for r in self.execute(c,sql,args).fetchall()]
    def one(self,sql,args=()):
        rows=self.all(sql,args)
        return rows[0] if rows else None
    def write(self,sql,args=()):
        with self.tx(True) as c:self.execute(c,sql,args)
    def lock(self,c,key):
        if self.pg:self.execute(c,"SELECT pg_advisory_xact_lock(hashtext(?))",(key,))
    def init(self):
        with self.tx(True) as c:
            self.lock(c,"schema")
            for sql in SCHEMA.split(";"):
                if sql.strip(): self.execute(c,sql)
            for row in [("TOM-1001","Margherita pizza",399,"delivered",2,0),("TOM-1002","Vegetable biryani",279,"cancelled",1,0),("TOM-1003","Grocery basket",849,"delivered",45,0),("TOM-1004","Burger combo",299,"delivered",3,1)]:
                self.execute(c,"INSERT INTO orders VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",row)
            for v,t,a in [(1,"Classify this refund request as eligible or ineligible. Return only the label. Request: {request}",1),(2,"Return only eligible or ineligible. Cancelled orders and delivered orders within 7 days are eligible unless already refunded. Request: {request}",0)]:
                self.execute(c,"INSERT INTO prompts VALUES (?,?,?,?,?) ON CONFLICT(name,version) DO NOTHING",("refund_classifier",v,t,a,time.time()))
            self.execute(c,"INSERT INTO datasets VALUES (?,?,?,?) ON CONFLICT(id) DO NOTHING",("refund-demo","Refund eligibility",dumps([{"variables":{"request":"Cancelled yesterday, not refunded"},"expected":"eligible"},{"variables":{"request":"Delivered 45 days ago"},"expected":"ineligible"},{"variables":{"request":"Already refunded yesterday"},"expected":"ineligible"},{"variables":{"request":"Delivered 2 days ago, not refunded"},"expected":"eligible"}]),time.time()))
        if config.DEMO_KEY and not self.authenticate(config.DEMO_KEY):
            try:self.create_team({"name":"Refund Demo","rpm":60,"budget_inr":100,"token_budget":500000},config.DEMO_KEY)
            except Exception:
                if not self.authenticate(config.DEMO_KEY):raise
        public_key=config.public_demo_key()
        if public_key and not self.one("SELECT id FROM api_keys WHERE hash=?",(digest(public_key),)):
            try:self.create_team({"name":"Public Demo","rpm":15,"budget_inr":5,"token_budget":100000,"cache_ttl":0},public_key)
            except Exception:
                if not self.one("SELECT id FROM api_keys WHERE hash=?",(digest(public_key),)):raise
    def create_team(self,data,key=None):
        tid=uid(); key=key or "tom_"+secrets.token_urlsafe(32)
        row=(tid,data.get("name","Evaluation Team"),int(data.get("rpm",60)),float(data.get("budget_inr",1000)),int(data.get("token_budget",1000000)),data.get("policy","cheapest"),dumps(data.get("blocked_topics",[])),int(data.get("cache_ttl",3600)),float(data.get("cache_threshold",.95)),time.time())
        with self.tx(True) as c:
            self.execute(c,"INSERT INTO teams VALUES (?,?,?,?,?,?,?,?,?,?)",row)
            self.execute(c,"INSERT INTO api_keys VALUES (?,?,?,?,?,?)",(uid(),tid,digest(key),key[:12],1,time.time()))
        return tid,key
    def authenticate(self,key):
        return self.one("SELECT t.*,k.id AS key_id FROM teams t JOIN api_keys k ON t.id=k.team_id WHERE k.hash=? AND k.active=1",(digest(key),))
    def new_key(self,team):
        if not self.one("SELECT id FROM teams WHERE id=?",(team,)):raise KeyError("team not found")
        key="tom_"+secrets.token_urlsafe(32)
        self.write("INSERT INTO api_keys VALUES (?,?,?,?,?,?)",(uid(),team,digest(key),key[:12],1,time.time()))
        return key
    def authenticate_and_rate(self,key):
        """Auth and rate limit in one DB operation/transaction; atomic upsert
        prevents concurrent requests from overshooting the per-key window."""
        minute=int(time.time()//60)
        with self.tx(True) as c:
            row=self.execute(c,"SELECT t.*,k.id AS key_id FROM teams t JOIN api_keys k ON t.id=k.team_id WHERE k.hash=? AND k.active=1",(digest(key),)).fetchone()
            if not row:return None,False
            team=dict(row)
            if team["rpm"]<=0:return team,False
            result=self.execute(c,"INSERT INTO limits VALUES (?,?,1) ON CONFLICT(key_id,minute) DO UPDATE SET count=limits.count+1 WHERE limits.count<? RETURNING count",(team["key_id"],minute,team["rpm"])).fetchone()
            self.execute(c,"DELETE FROM limits WHERE minute<?",(minute-2,))
            return team,result is not None
    def reserve(self,team,tokens,cost):
        """Reserve conservatively, under a cross-process team lock."""
        p=month(); rid=uid(); tid=team["id"]
        with self.tx(True) as c:
            self.lock(c,"budget:"+tid)
            self.execute(c,"INSERT INTO usage VALUES (?,?,0,0,0,0) ON CONFLICT(team_id,period) DO NOTHING",(tid,p))
            expired=self.execute(c,"SELECT * FROM reservations WHERE team_id=? AND expires<?",(tid,time.time())).fetchall()
            for e in expired:
                self.execute(c,"UPDATE usage SET reserved_tokens=reserved_tokens-?,reserved_inr=reserved_inr-? WHERE team_id=? AND period=?",(e["tokens"],e["inr"],tid,e["period"]))
                self.execute(c,"DELETE FROM reservations WHERE id=?",(e["id"],))
            r=self.execute(c,"SELECT * FROM usage WHERE team_id=? AND period=?",(tid,p)).fetchone()
            if team["token_budget"]<=0 or team["budget_inr"]<=0 or r["tokens"]+r["reserved_tokens"]+tokens>team["token_budget"] or r["inr"]+r["reserved_inr"]+cost>team["budget_inr"]+1e-9:return None
            self.execute(c,"UPDATE usage SET reserved_tokens=reserved_tokens+?,reserved_inr=reserved_inr+? WHERE team_id=? AND period=?",(tokens,cost,tid,p))
            self.execute(c,"INSERT INTO reservations VALUES (?,?,?,?,?,?)",(rid,tid,p,tokens,cost,time.time()+600))
        return rid
    def settle(self,rid,tokens,cost):
        with self.tx(True) as c:
            r=self.execute(c,"SELECT * FROM reservations WHERE id=?",(rid,)).fetchone()
            if not r:return
            self.lock(c,"budget:"+r["team_id"])
            r=self.execute(c,"SELECT * FROM reservations WHERE id=?",(rid,)).fetchone()
            if not r:return
            self.execute(c,"UPDATE usage SET reserved_tokens=reserved_tokens-?,reserved_inr=reserved_inr-?,tokens=tokens+?,inr=inr+? WHERE team_id=? AND period=?",(r["tokens"],r["inr"],tokens,cost,r["team_id"],r["period"]))
            self.execute(c,"DELETE FROM reservations WHERE id=?",(rid,))
    def render_prompt(self,name,variables,version=None):
        row=self.one("SELECT * FROM prompts WHERE name=? AND "+("version=?" if version is not None else "active=1"),(name,version) if version is not None else (name,))
        if not row:raise KeyError("Prompt not found")
        # Strict format_map for simple named variables. Reject attribute/index syntax.
        import string
        for _, field, spec, conversion in string.Formatter().parse(row["template"]):
            if field is not None and (not field.isidentifier() or spec or conversion):raise ValueError("Prompt variables must be simple names")
        return row["template"].format_map(variables),row["version"]
    def promote(self,name,version):
        with self.tx(True) as c:
            self.lock(c,"prompt:"+name)
            if not self.execute(c,"SELECT version FROM prompts WHERE name=? AND version=?",(name,version)).fetchone():raise KeyError("version not found")
            self.execute(c,"UPDATE prompts SET active=0 WHERE name=?",(name,))
            self.execute(c,"UPDATE prompts SET active=1 WHERE name=? AND version=?",(name,version))
db=DB(config.DATABASE_URL)
