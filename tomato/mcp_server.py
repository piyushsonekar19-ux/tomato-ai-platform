"""Optional MCP server. Run: pip install mcp; python -m tomato.mcp_server"""
from datetime import datetime,timedelta,timezone
import json
from mcp.server.fastmcp import FastMCP
from .store import db

mcp=FastMCP("Tomato Platform")
@mcp.tool()
def top_spending_team_yesterday() -> dict:
    """Which team spent the most yesterday (UTC)? No prompt text is exposed."""
    today=datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
    yesterday=today-timedelta(days=1)
    rows=db.all("SELECT t.data,teams.name FROM traces t JOIN teams ON t.team_id=teams.id WHERE t.created>=? AND t.created<?",(yesterday.timestamp(),today.timestamp()))
    totals={}
    for row in rows:
        t=json.loads(row["data"]);tid=t["team_id"]
        if tid not in totals:totals[tid]={"team":row["name"],"cost_inr":0}
        totals[tid]["cost_inr"]+=t["cost_inr"]
    top=max(totals.values(),key=lambda x:x["cost_inr"]) if totals else None
    return {"date_utc":str(yesterday.date()),"top_team":top,"team_count":len(totals)}
@mcp.tool()
def spend_by_team_today() -> list[dict]:
    """Return today's cumulative provider spend per team, in INR."""
    start=datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    rows=db.all("SELECT t.data,teams.name FROM traces t JOIN teams ON t.team_id=teams.id WHERE t.created>=?",(start,))
    sums={}
    for row in rows:
        t=json.loads(row["data"]);tid=t["team_id"]
        if tid not in sums:sums[tid]={"team":row["name"],"cost_inr":0}
        sums[tid]["cost_inr"]+=t["cost_inr"]
    return sorted(sums.values(),key=lambda x:-x["cost_inr"])
if __name__=="__main__":
    db.init()
    mcp.run(transport="stdio")
