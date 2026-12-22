"""Guardrails deliberately redact inputs and never retain original prompts in traces."""
import re, json, unicodedata
import jsonschema

PATTERNS = [
    ("AADHAAR", re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")),
    ("PAN", re.compile(r"(?i)\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("EMAIL", re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?91[ -]?)?(?:\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}|\d{5}[ .-]\d{5})(?!\d)")),
]

def redact(value):
    count=0
    if isinstance(value,str):
        # Normalize Hindi/other Unicode decimal digits without altering other script.
        value="".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in value)
        for name,pattern in PATTERNS:
            value,n=pattern.subn("["+name+"_REDACTED]",value);count+=n
        return value,count
    if isinstance(value,list):
        result=[]
        for v in value:
            x,n=redact(v);result.append(x);count+=n
        return result,count
    if isinstance(value,dict):
        result={}
        for k,v in value.items():
            x,n=redact(v);result[k]=x;count+=n
        return result,count
    return value,0

def blocked(text,topics):
    normal=unicodedata.normalize("NFKC",text).casefold()
    return next((topic for topic in topics if topic and re.search(r"(?<!\w)"+re.escape(topic.casefold())+r"(?!\w)",normal)),None)

def schema_for(body):
    rf=body.get("response_format") or {}
    if rf.get("type")=="json_schema":
        schema=rf.get("json_schema",{}).get("schema")
        if not isinstance(schema,dict):raise ValueError("json_schema.schema must be an object")
        jsonschema.Draft202012Validator.check_schema(schema)
        return schema
    if rf.get("type")=="json_object":return {"type":"object"}
    return None

def validate(content,schema):
    try:
        obj=json.loads(content)
        jsonschema.Draft202012Validator(schema).validate(obj)
        return True
    except (ValueError,jsonschema.ValidationError,TypeError):return False
