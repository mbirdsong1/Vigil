"""Read-only widget for SAP Fiori. Runs apart from the main app, so hosting it exposes nothing else."""
import os, secrets, sqlite3
from pathlib import Path
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse

HERE = Path(__file__).resolve().parent
try:
    from dotenv import load_dotenv
    load_dotenv(HERE.parent / ".env")
except ImportError:
    pass

KEY_FILE = HERE / "widget_key.txt"
if not os.getenv("WIDGET_KEY") and not KEY_FILE.exists():
    KEY_FILE.write_text(secrets.token_urlsafe(32))
KEY = os.getenv("WIDGET_KEY") or KEY_FILE.read_text().strip()
if len(KEY) < 24:
    raise RuntimeError("WIDGET_KEY must be at least 24 characters.")
# Space-separated SAP addresses allowed to frame the widget, e.g. https://my-sap.example.com
FRAMES = os.getenv("WIDGET_FRAME_ORIGINS", "").replace(";", " ").strip()
OPEN = "e.result='Violation' AND e.review_status IN ('Unreviewed','Needs investigation')"

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = f"default-src 'self' 'unsafe-inline'; frame-ancestors 'self' {FRAMES}"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/widget")
def page():
    return FileResponse(HERE / "static" / "widget.html")


@app.get("/widget/data")
def data(authorization: str = Header("")):
    if not secrets.compare_digest(authorization.encode(), f"Bearer {KEY}".encode()):
        raise HTTPException(401, "Wrong access key.")
    conn = sqlite3.connect(f"{(HERE / 'vigil.db').as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    q = lambda sql: [dict(r) for r in conn.execute(sql).fetchall()]
    try:
        return JSONResponse({
            "count": q("SELECT COUNT(*) n FROM decisions")[0]["n"],
            "totals": q("SELECT COALESCE(NULLIF(currency,''),'USD') currency, SUM(amount) amount FROM decisions GROUP BY 1"),
            "waiting": q(f"SELECT COUNT(*) n FROM evaluations e WHERE {OPEN}")[0]["n"],
            "review": q(f"""SELECT d.decision_id, d.agent_name, d.amount, d.currency, p.name policy, p.severity,
                e.review_status FROM evaluations e JOIN decisions d ON d.id=e.decision_row_id
                JOIN policies p ON p.id=e.policy_id WHERE {OPEN} ORDER BY e.id DESC LIMIT 8"""),
            "recent": q("SELECT decision_id, agent_name, action, amount, currency FROM decisions ORDER BY id DESC LIMIT 8"),
        })
    finally:
        conn.close()
