"""Logins and roles, team app keys, and the ERP intake. One installation serves one company."""
import hashlib, hmac, json, os, secrets, time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

router = APIRouter()
HERE = Path(__file__).resolve().parent
SECRET = HERE / "session_secret.txt"
if not SECRET.exists():
    SECRET.write_text(secrets.token_hex(32))
ROLES = {"viewer", "reviewer", "admin"}


def _db():
    from .app import db
    conn = db()
    conn.execute("CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY, salt TEXT, hash TEXT, role TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS app_keys(hash TEXT PRIMARY KEY, name TEXT, team TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS erp_seen(key TEXT PRIMARY KEY)")
    return conn


def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()


def _sign(text):
    return hmac.new(SECRET.read_text().encode(), text.encode(), "sha256").hexdigest()


def _user(request):
    token, _, sig = request.cookies.get("session", "").rpartition("|")
    name, _, rest = token.partition("|")
    if not token or not hmac.compare_digest(sig, _sign(token)) or int(rest or 0) < time.time():
        return None
    with _db() as conn:
        return conn.execute("SELECT name, role FROM users WHERE name=?", (name,)).fetchone()


async def guard(request: Request, call_next):
    path, method = request.url.path, request.method
    if path.startswith("/static/") or path in {"/login", "/api/login", "/api/agent/decisions"}:
        return await call_next(request)
    deny = lambda code, why: JSONResponse({"detail": why}, status_code=code)
    if path.startswith(("/v1/", "/api/erp/")):  # Machines use a team key.
        key = request.headers.get("authorization", "").removeprefix("Bearer ")
        with _db() as conn:
            row = conn.execute("SELECT name, team FROM app_keys WHERE hash=?",
                               (hashlib.sha256(key.encode()).hexdigest(),)).fetchone()
        if not row:
            return deny(401, "A Vigil app key is required.")
        request.state.team = row["team"]
        return await call_next(request)
    user = _user(request)
    if not user:
        return deny(401, "Sign in first.") if path.startswith("/api/") else RedirectResponse("/login?next=companion" if path == "/companion" else "/login")
    everyone = path.startswith(("/api/chat", "/api/scan", "/api/conversations", "/api/gateway/attachments", "/api/logout"))
    admin_only = path.startswith(("/admin", "/api/admin", "/api/integration"))
    reviewer_only = path.startswith("/api/gateway/") and not everyone
    role = user["role"]
    allowed = (role == "admin" or (not admin_only and (everyone or (
        method == "GET" and (not reviewer_only or role == "reviewer"))
        or (role == "reviewer" and path.startswith("/api/audit/")))))
    return await call_next(request) if allowed else deny(403, "Your role does not allow this.")


@router.get("/login")
def login_page():
    return FileResponse(HERE / "static" / "login.html")


@router.get("/companion")
def companion_page():
    return FileResponse(HERE / "static" / "companion.html")


@router.get("/api/companion")
def companion_data(request: Request):
    if _user(request)["role"] not in {"reviewer", "admin"}:
        raise HTTPException(403, "Your role cannot view ERP items.")
    if not os.getenv("ERP_SYSTEM"):
        raise HTTPException(400, "No ERP is connected. Set ERP_SYSTEM and restart.")
    from .erp_link import overview
    return overview()


@router.get("/admin")
def admin_page():
    return FileResponse(HERE / "static" / "admin.html")


@router.post("/api/login")
def login(data: dict, request: Request, response: Response):
    name, password = str(data.get("name", "")).strip(), str(data.get("password", ""))
    with _db() as conn:
        if not conn.execute("SELECT 1 FROM users").fetchone():  # First account is the administrator.
            if request.client.host not in {"127.0.0.1", "::1"} or len(password) < 12 or not name:
                raise HTTPException(400, "Create the first admin on the server itself, with 12+ characters.")
            _add_user(conn, name, password, "admin")
        row = conn.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()
    if not row or not hmac.compare_digest(row["hash"], _hash(password, row["salt"])):
        time.sleep(1)
        raise HTTPException(401, "Wrong name or password.")
    token = f"{name}|{int(time.time()) + 28800}"
    response.set_cookie("session", f"{token}|{_sign(token)}", httponly=True, samesite="lax",
                        secure=request.url.scheme == "https", max_age=28800)
    return {"ok": True}


def _add_user(conn, name, password, role):
    if len(password) < 12 or role not in ROLES or not name or "|" in name:
        raise HTTPException(400, "Need a name, a 12+ character password and a valid role.")
    salt = secrets.token_hex(16)
    conn.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?)", (name, salt, _hash(password, salt), role))


@router.post("/api/logout")
def logout(response: Response):
    response.delete_cookie("session")
    return {"ok": True}


@router.get("/api/admin")
def admin_list():
    with _db() as conn:
        return {"users": [dict(r) for r in conn.execute("SELECT name, role FROM users")],
                "keys": [dict(r) for r in conn.execute("SELECT name, team FROM app_keys")]}


@router.post("/api/admin/user")
def add_user(data: dict, request: Request):
    if data.get("name") == _user(request)["name"] and data.get("role") != "admin":
        raise HTTPException(400, "You cannot remove your own admin role.")
    with _db() as conn:
        _add_user(conn, str(data.get("name", "")).strip(), str(data.get("password", "")), data.get("role"))
    return {"message": "User saved."}


@router.post("/api/admin/key")
def add_key(data: dict):
    key = "mat-" + secrets.token_urlsafe(32)
    with _db() as conn:
        conn.execute("DELETE FROM app_keys WHERE name=?", (data.get("name"),))
        conn.execute("INSERT INTO app_keys VALUES(?,?,?)",
                     (hashlib.sha256(key.encode()).hexdigest(), data.get("name"), data.get("team")))
    return {"message": f"Copy this key now, it is not shown again: {key}"}


def _record(event, team):
    missing = [f for f in ("erp", "company", "document", "event", "amount") if event.get(f) in (None, "")]
    if missing:
        raise HTTPException(400, "ERP record is missing: " + ", ".join(missing))
    try:
        amount = float(str(event["amount"]).replace(",", ""))
    except ValueError:
        raise HTTPException(400, "ERP amount must be a number.")
    return {**event, "amount": amount, "team": team, "agent_name": f"ERP {event['erp']}", "action": event["event"],
            "decision_id": f"{event['company']}-{event['document']}",
            "decision_type": event.get("decision_type", "erp"), "actor_type": event.get("actor_type", "unknown")}


@router.post("/api/erp/events")
def erp_events(data: dict, request: Request):
    from .app import store_decisions, normalize_decision
    records = [_record(e, request.state.team) for e in data.get("events", [])[:1000]]
    for r in records:
        normalize_decision(r)  # Reject bad amounts before anything is marked as seen.
    new = []
    with _db() as conn:
        for r in records:
            key = json.dumps([r["erp"], r["company"], r["document"], r["event"], str(r.get("event_id", ""))])
            if conn.execute("INSERT OR IGNORE INTO erp_seen VALUES(?)", (key,)).rowcount:
                new.append(r)
    if new:
        store_decisions(new, "ERP intake")
    return {"received": len(records), "new": len(new), "duplicates_skipped": len(records) - len(new)}


@router.post("/api/erp/reconcile")
def reconcile(data: dict):
    """Compare the ERP's own count and total of documents with what arrived."""
    with _db() as conn:
        row = conn.execute("""SELECT COUNT(*) n, COALESCE(SUM(amount),0) total FROM (
            SELECT MAX(amount) amount FROM decisions WHERE json_extract(raw_json,'$.erp')=?
            AND json_extract(raw_json,'$.company')=? GROUP BY json_extract(raw_json,'$.document'))""",
                           (data.get("erp"), data.get("company"))).fetchone()
    match = row["n"] == int(data.get("count", -1)) and abs(row["total"] - float(data.get("total", 0))) < 0.01
    return {"match": match, "vigil_count": row["n"], "vigil_total": row["total"]}


@router.post("/api/erp/check")
def check(data: dict, request: Request):
    """Ask before releasing or posting. Nothing is stored; the ERP workflow must obey the answer."""
    from .app import policy_rules, evaluate_one, in_scope
    record = {**_record(data, request.state.team), "_row": 2**62}
    with _db() as conn:
        policies = conn.execute("SELECT * FROM policies WHERE active=1").fetchall()
    verdict, reasons, rank = "allow", [], {"allow": 0, "warn": 1, "approve": 2, "block": 3}
    for policy in policies:
        rules = policy_rules(policy)
        if in_scope(record, rules):
            result, why, _ = evaluate_one(record, policy)
            if result == "Violation":
                action = rules.get("action", "warn")
                verdict = max(verdict, action, key=rank.get)
                reasons.append(f"{policy['name']}: {why}")
    return {"verdict": verdict, "reasons": reasons}


def history_match(record, field, operator, value):
    """Conditions that need earlier records: duplicates, and totals split across several documents."""
    keys = [k.strip() for k in value.split(",")] if operator == "duplicate" else [field]
    if any(record.get(k) in (None, "") for k in keys):
        return False
    with _db() as conn:
        rows = conn.execute("SELECT raw_json FROM decisions WHERE id<?", (record.get("_row", 0),)).fetchall()
    old = [o for o in (json.loads(r["raw_json"]) for r in rows)
           if str(o.get("action")).lower() not in {"denied", "rejected"}]
    # Several events on one document are one transaction, not repeats.
    docs = {o.get("document", o.get("decision_id")): o for o in old
            if o.get("document") != record.get("document") or o.get("company") != record.get("company")}
    same = [o for o in docs.values() if all(str(o.get(k)) == str(record.get(k)) for k in keys)]
    if operator == "duplicate":
        same = [o for o in same if str(o.get(field)) == str(record.get(field))]
        return bool(same) and record.get(field) not in (None, "")

    def when(r):
        try:
            d = datetime.fromisoformat(str(r.get("timestamp")).replace("Z", "+00:00"))
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            return datetime.now(timezone.utc)
    recent = [o for o in same if abs(when(record) - when(o)) <= timedelta(days=7)]
    return sum(float(o.get("amount") or 0) for o in [*recent, record]) > float(value)
