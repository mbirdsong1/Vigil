from __future__ import annotations

import csv
import io
import json
import sqlite3
import uuid
import secrets
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates


BASE_DIR = Path(__file__).resolve().parent
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR.parent / ".env")
except ImportError:
    pass
DB_PATH = BASE_DIR / "vigil.db"
app = FastAPI(title="Vigil", description="Independent assurance for AI-agent decisions")
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))
IMPORT_PREVIEWS: dict[str, list[dict[str, Any]]] = {}
POLICY_PREVIEWS: dict[str, list[dict[str, Any]]] = {}
POLICY_DOCUMENT_DRAFTS: dict[str, list[dict[str, Any]]] = {}

STANDARD_FIELDS = ["decision_id", "agent_name", "timestamp", "decision_type", "action", "amount", "currency", "reasoning", "manager_approval", "transaction_record"]


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS policies (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, description TEXT DEFAULT '',
            trigger_field TEXT NOT NULL, trigger_operator TEXT NOT NULL, trigger_value TEXT NOT NULL,
            required_field TEXT NOT NULL, required_operator TEXT NOT NULL, required_value TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'High', vigil_field TEXT DEFAULT 'amount',
            active INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, import_id TEXT NOT NULL, decision_id TEXT NOT NULL,
            agent_name TEXT DEFAULT '', timestamp TEXT DEFAULT '', decision_type TEXT DEFAULT '',
            action TEXT DEFAULT '', amount REAL DEFAULT 0, currency TEXT DEFAULT '', reasoning TEXT DEFAULT '',
            raw_json TEXT NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS evaluations (
            id INTEGER PRIMARY KEY AUTOINCREMENT, decision_row_id INTEGER NOT NULL, policy_id INTEGER NOT NULL,
            policy_version INTEGER NOT NULL, result TEXT NOT NULL, explanation TEXT NOT NULL,
            exposure REAL DEFAULT 0, review_status TEXT NOT NULL DEFAULT 'Unreviewed', review_note TEXT DEFAULT '', created_at TEXT NOT NULL,
            FOREIGN KEY(decision_row_id) REFERENCES decisions(id), FOREIGN KEY(policy_id) REFERENCES policies(id))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS integration_settings (
            id INTEGER PRIMARY KEY CHECK (id=1), api_key TEXT NOT NULL, created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS import_batches (
            id TEXT PRIMARY KEY, filename TEXT NOT NULL, row_count INTEGER NOT NULL,
            created_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS promptguard_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, trace_id TEXT NOT NULL, created_at TEXT NOT NULL,
            provider TEXT NOT NULL, model TEXT NOT NULL, prompt_preview TEXT NOT NULL,
            prompt_text TEXT NOT NULL, decision TEXT NOT NULL, score INTEGER NOT NULL,
            categories TEXT NOT NULL DEFAULT '', explanation TEXT NOT NULL, degraded INTEGER NOT NULL DEFAULT 0)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS llm_interactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT, trace_id TEXT NOT NULL, request_id TEXT NOT NULL,
            created_at TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
            prompt_event_id INTEGER, prompt_text TEXT NOT NULL, response_text TEXT NOT NULL,
            tool_calls_json TEXT, status TEXT NOT NULL, duration_ms INTEGER NOT NULL, output_decision TEXT,
            output_score INTEGER, output_explanation TEXT,
            FOREIGN KEY(prompt_event_id) REFERENCES promptguard_events(id))""")
        interaction_columns = {row[1] for row in conn.execute("PRAGMA table_info(llm_interactions)").fetchall()}
        if "tool_calls_json" not in interaction_columns:
            conn.execute("ALTER TABLE llm_interactions ADD COLUMN tool_calls_json TEXT")
        if "rules" not in {r[1] for r in conn.execute("PRAGMA table_info(policies)")}:
            conn.execute("ALTER TABLE policies ADD COLUMN rules TEXT")
        conn.execute("""CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        if "owner" not in {r[1] for r in conn.execute("PRAGMA table_info(conversations)")}:
            conn.execute("ALTER TABLE conversations ADD COLUMN owner TEXT")
        for column in ("decision_status", "decision_note"):
            if column not in interaction_columns:
                conn.execute(f"ALTER TABLE llm_interactions ADD COLUMN {column} TEXT")
        conn.execute("""UPDATE llm_interactions SET decision_status='failed',
            decision_note='The app closed before decision capture finished.' WHERE decision_status='pending'""")
        conn.execute("""CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, pinned INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, role TEXT NOT NULL,
            content TEXT NOT NULL, display TEXT NOT NULL, attachment TEXT DEFAULT '', model TEXT, provider TEXT,
            status TEXT, scan_decision TEXT, scan_score INTEGER, excluded INTEGER NOT NULL DEFAULT 0,
            interaction_id INTEGER, created_at TEXT NOT NULL)""")
        if not conn.execute("SELECT 1 FROM integration_settings WHERE id=1").fetchone():
            conn.execute("INSERT INTO integration_settings(id,api_key,created_at) VALUES(1,?,?)",
                         (secrets.token_urlsafe(32), datetime.now(timezone.utc).isoformat()))
        # Lightweight schema migration for databases created by an earlier prototype build.
        evaluation_columns = {row[1] for row in conn.execute("PRAGMA table_info(evaluations)").fetchall()}
        if "review_status" not in evaluation_columns:
            conn.execute("ALTER TABLE evaluations ADD COLUMN review_status TEXT NOT NULL DEFAULT 'Unreviewed'")
        if "review_note" not in evaluation_columns:
            conn.execute("ALTER TABLE evaluations ADD COLUMN review_note TEXT DEFAULT ''")


init_db()


from .enterprise import guard, router as enterprise_router
app.middleware("http")(guard)
app.include_router(enterprise_router)
from . import erp_link  # Starts ERP sync at launch when ERP_SYSTEM is set.


@app.middleware("http")
async def local_requests_only(request: Request, call_next):
    """Stop other websites open in the same browser from using saved API keys."""
    host = request.headers.get("host", "")
    name = host.rsplit(":", 1)[0]
    if name not in {"127.0.0.1", "localhost", *os.getenv("VIGIL_ALLOWED_HOSTS", "").split(",")}:
        return JSONResponse({"detail": "Open Vigil at http://127.0.0.1:8000"}, status_code=403)
    origin = request.headers.get("origin")
    if request.method not in {"GET", "HEAD"} and origin and urlparse(origin).netloc != host:
        return JSONResponse({"detail": "Cross-site request refused."}, status_code=403)
    return await call_next(request)


# Keep Vigil's FastAPI application as the host for the OpenAI-compatible gateway.
from .gateway import router as gateway_router
app.include_router(gateway_router)
from .chat import router as chat_router
app.include_router(chat_router)


def parse_value(value: Any) -> Any:
    if isinstance(value, str):
        s = value.strip()
        if s.lower() in {"true", "yes", "1"}: return True
        if s.lower() in {"false", "no", "0"}: return False
        try:
            if s != "": return float(s) if "." in s else int(s)
        except ValueError:
            pass
        return s
    return value


def compare(left: Any, operator: str, right: Any) -> bool:
    left, right = parse_value(left), parse_value(right)
    try:
        if operator == "equals": return str(left).lower() == str(right).lower()
        if operator == "not_equals": return str(left).lower() != str(right).lower()
        if operator == "gt": return float(left) > float(right)
        if operator == "gte": return float(left) >= float(right)
        if operator == "lt": return float(left) < float(right)
        if operator == "lte": return float(left) <= float(right)
        if operator == "is_true": return left is True
        if operator == "is_false": return left is False
        if operator == "not_empty": return left is not None and str(left).strip() != ""
        if operator == "is_empty": return left is None or str(left).strip() == ""
    except (TypeError, ValueError):
        return False
    return False


OPERATORS = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<=", "equals": "is", "not_equals": "is not",
             "same_as": "equals field", "differs_from": "differs from field", "duplicate": "is repeated with the same",
             "total_over": "7-day total is over", "is_true": "is true", "is_false": "is false", "not_empty": "is filled in", "is_empty": "is empty"}
NO_VALUE = {"is_true", "is_false", "not_empty", "is_empty"}


def policy_rules(policy) -> dict[str, Any]:
    """Conditions of a policy. Policies saved before flexible conditions have one of each."""
    if policy["rules"]:
        return json.loads(policy["rules"])
    one = lambda p: {"field": policy[p + "_field"], "operator": policy[p + "_operator"], "value": policy[p + "_value"]}
    return {"when": [one("trigger")], "when_mode": "all", "then": [one("required")], "then_mode": "all"}


def describe(items: list[dict], mode: str) -> str:
    text = [f"{c['field']} {OPERATORS[c['operator']]}" + ("" if c["operator"] in NO_VALUE else f" {c['value']}")
            for c in items]
    return (" or " if mode == "any" else " and ").join(text)


def clean_rules(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise HTTPException(400, "Invalid policy conditions.")
    rules: dict[str, Any] = {}
    for part in ("when", "then"):
        rules[part] = []
        for c in raw.get(part) or []:
            field, op = str(c.get("field", "")).strip(), c.get("operator")
            value = str(c.get("value", "")).strip()
            if not field or op not in OPERATORS or (op not in NO_VALUE and not value):
                raise HTTPException(400, "Finish or remove each condition: it needs a field, an operator and a value.")
            rules[part].append({"field": field, "operator": op, "value": value})
        rules[part + "_mode"] = "any" if raw.get(part + "_mode") == "any" else "all"
    if not rules["then"]:
        raise HTTPException(400, "Add at least one requirement.")
    rules["scope"] = {k: str(v).strip() for k, v in (raw.get("scope") or {}).items()
                      if k in {"team", "agent_name", "decision_type"} and str(v).strip()}
    rules["action"] = raw.get("action") if raw.get("action") in {"warn", "approve", "block"} else "warn"
    rules["test"] = bool(raw.get("test"))
    return rules


def in_scope(record: dict[str, Any], rules: dict) -> bool:
    return all(str(want).lower() in str(record.get(key, "")).lower() for key, want in rules.get("scope", {}).items())


def holds(record: dict[str, Any], c: dict) -> bool:
    field, op, value = c["field"], c["operator"], c["value"]
    if op in {"duplicate", "total_over"}:
        from .enterprise import history_match
        return history_match(record, field, op, value)
    if op in {"same_as", "differs_from"}:
        left, right = str(record.get(field) or "").strip().lower(), str(record.get(value) or "").strip().lower()
        return bool(left and right) and (left == right) == (op == "same_as")
    return compare(record.get(field), op, value)


def evaluate_one(record: dict[str, Any], policy: sqlite3.Row) -> tuple[str, str, float]:
    rules = policy_rules(policy)

    def met(part: str) -> bool:
        check = any if rules[part + "_mode"] == "any" else all
        return check(holds(record, c) for c in rules[part])

    if rules["when"] and not met("when"):
        return "Compliant", "Policy trigger condition was not met.", 0.0
    required = describe(rules["then"], rules["then_mode"])
    if met("then"):
        return "Compliant", f"Requirement satisfied: {required}.", 0.0
    try: exposure = float(record.get(policy["vigil_field"], 0) or 0)
    except (TypeError, ValueError): exposure = 0.0
    when = describe(rules["when"], rules["when_mode"])
    return "Violation", (f"When {when}, " if when else "Always: ") + f"required {required}.", exposure


def evaluate_decision_rows(decision_row_ids: list[int] | None = None, policy_ids: list[int] | None = None) -> None:
    with db() as conn:
        if policy_ids:
            placeholders = ",".join("?" for _ in policy_ids)
            policies = conn.execute(f"SELECT * FROM policies WHERE active=1 AND id IN ({placeholders})", policy_ids).fetchall()
        else:
            policies = conn.execute("SELECT * FROM policies WHERE active=1").fetchall()
        if decision_row_ids is None:
            decisions = conn.execute("SELECT * FROM decisions ORDER BY id DESC").fetchall()
        elif not decision_row_ids:
            return
        else:
            placeholders = ",".join("?" for _ in decision_row_ids)
            decisions = conn.execute(f"SELECT * FROM decisions WHERE id IN ({placeholders})", decision_row_ids).fetchall()
        now = datetime.now(timezone.utc).isoformat()
        for decision in decisions:
            record = json.loads(decision["raw_json"])
            for policy in policies:
                rules = policy_rules(policy)
                record["_row"] = decision["id"]
                if not in_scope(record, rules):
                    continue
                result, explanation, exposure = evaluate_one(record, policy)
                if record.get("erp") and str(record.get("action")).lower() in {"denied", "rejected"}:
                    result, explanation, exposure = "Compliant", "Denied, so no payment was released.", 0.0
                if rules.get("test") and result == "Violation":
                    result, exposure = "Test violation", 0.0
                conn.execute("INSERT INTO evaluations(decision_row_id,policy_id,policy_version,result,explanation,exposure,created_at) VALUES(?,?,?,?,?,?,?)",
                             (decision["id"], policy["id"], policy["version"], result, explanation, exposure, now))


def get_integration_key() -> str:
    with db() as conn:
        row = conn.execute("SELECT api_key FROM integration_settings WHERE id=1").fetchone()
        return row["api_key"]


def normalize_decision(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise HTTPException(400, "Each decision must be a JSON object.")
    normalized = dict(payload)
    normalized.setdefault("decision_id", str(uuid.uuid4()))
    normalized.setdefault("agent_name", "Unknown agent")
    normalized.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
    normalized.setdefault("decision_type", "")
    normalized.setdefault("action", "unknown")
    normalized.setdefault("amount", 0)
    normalized.setdefault("currency", "")
    normalized.setdefault("reasoning", "")
    try:
        normalized["amount"] = float(normalized.get("amount") or 0)
    except (TypeError, ValueError):
        raise HTTPException(400, "Decision amount must be numeric.")
    return normalized


def store_decisions(records: list[dict[str, Any]], source_name: str) -> dict[str, Any]:
    import_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc).isoformat()
    inserted: list[int] = []
    with db() as conn:
        conn.execute("INSERT INTO import_batches(id,filename,row_count,created_at) VALUES(?,?,?,?)",
                     (import_id, source_name, len(records), now))
        for record in records:
            normalized = normalize_decision(record)
            cur = conn.execute("""INSERT INTO decisions(import_id,decision_id,agent_name,timestamp,decision_type,action,amount,currency,reasoning,raw_json,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (import_id, str(normalized["decision_id"]), str(normalized.get("agent_name", "")),
                 str(normalized.get("timestamp", "")), str(normalized.get("decision_type", "")),
                 str(normalized.get("action", "")), normalized["amount"], str(normalized.get("currency", "")),
                 str(normalized.get("reasoning", "")), json.dumps(normalized, default=str), now))
            inserted.append(cur.lastrowid)
    evaluate_decision_rows(inserted)
    return {"import_id": import_id, "imported": len(inserted),
            "message": f"Received {len(inserted):,} decisions and evaluated them against active policies."}


def require_agent_key(x_vigil_key: str | None) -> None:
    if not x_vigil_key or not secrets.compare_digest(x_vigil_key, get_integration_key()):
        raise HTTPException(401, "Missing or invalid X-Vigil-Key header.")


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    return templates.TemplateResponse(request=request, name="index.html", context={"request": request})


@app.get("/api/policies")
async def get_policies():
    with db() as conn:
        rows = conn.execute("SELECT * FROM policies ORDER BY id DESC").fetchall()
    result = []
    for row in rows:
        rules = policy_rules(row)
        result.append({**dict(row), "when_text": describe(rules["when"], rules["when_mode"]) if rules["when"] else "",
                       "then_text": describe(rules["then"], rules["then_mode"])})
    return result


@app.post("/api/policies")
async def create_policy(payload: dict[str, Any]):
    name = str(payload.get("name", "")).strip()
    if not name:
        raise HTTPException(400, "Give the policy a name.")
    rules = clean_rules(payload.get("rules"))
    # The older single-condition columns keep the first condition, or stay blank.
    first = lambda part: (rules[part] or [{"field": "", "operator": "", "value": ""}])[0]
    when, then = first("when"), first("then")
    with db() as conn:
        cur = conn.execute("""INSERT INTO policies(name,description,trigger_field,trigger_operator,trigger_value,
            required_field,required_operator,required_value,severity,vigil_field,created_at,rules)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (name, payload.get("description", ""), when["field"], when["operator"], when["value"],
             then["field"], then["operator"], then["value"], payload.get("severity") or "High",
             payload.get("vigil_field") or "amount", datetime.now(timezone.utc).isoformat(), json.dumps(rules)))
        policy_id = cur.lastrowid
    evaluate_decision_rows(policy_ids=[policy_id])
    return {"id": policy_id, "message": "Policy created. Existing decisions were checked against it."}


@app.post("/api/policies/{policy_id}/toggle")
async def toggle_policy(policy_id: int):
    with db() as conn:
        row = conn.execute("SELECT active FROM policies WHERE id=?", (policy_id,)).fetchone()
        if not row: raise HTTPException(404, "Policy not found")
        conn.execute("UPDATE policies SET active=?, version=version+1 WHERE id=?", (0 if row["active"] else 1, policy_id))
    return {"message": "Policy status updated."}


@app.post("/api/import/preview")
async def import_preview(file: UploadFile = File(...)):
    name = file.filename or "upload"
    raw = await file.read()
    try:
        if name.lower().endswith(".json"):
            parsed = json.loads(raw.decode("utf-8-sig"))
            if isinstance(parsed, dict): parsed = parsed.get("decisions", [parsed])
            if not isinstance(parsed, list) or not all(isinstance(x, dict) for x in parsed): raise ValueError("JSON must be an array of decision objects, or an object containing a 'decisions' array.")
            records = parsed
        elif name.lower().endswith(".csv"):
            records = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
        else:
            raise ValueError("Please upload a .csv or .json file.")
        if not records: raise ValueError("The file contains no decision rows.")
    except (UnicodeDecodeError, json.JSONDecodeError, csv.Error, ValueError) as exc:
        raise HTTPException(400, str(exc))
    token = str(uuid.uuid4())
    IMPORT_PREVIEWS[token] = records[:100000]
    headers = list(records[0].keys())
    return {"token": token, "filename": name, "row_count": len(records), "headers": headers, "sample": records[:3], "standard_fields": STANDARD_FIELDS}


@app.post("/api/import/commit")
async def import_commit(token: str = Form(...), filename: str = Form(...), mapping: str = Form(...)):
    records = IMPORT_PREVIEWS.pop(token, None)
    if records is None: raise HTTPException(400, "Import preview expired. Upload the file again.")
    try: field_map = json.loads(mapping)
    except json.JSONDecodeError: raise HTTPException(400, "Invalid column mapping.")
    normalized_records = []
    for index, source in enumerate(records, start=1):
        normalized = {target: parse_value(source.get(source_col)) for target, source_col in field_map.items()
                      if source_col and source_col in source}
        normalized.setdefault("decision_id", f"{uuid.uuid4().hex[:8]}-{index}")
        normalized_records.append(normalized)
    return store_decisions(normalized_records, filename)



def _extract_policy_text(filename: str, raw: bytes) -> str:
    suffix = Path(filename).suffix.lower()
    if suffix in {".txt", ".md"}:
        text = raw.decode("utf-8-sig", errors="replace")
    elif suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise HTTPException(400, "PDF reader dependency missing. Reinstall requirements.txt.")
        reader = PdfReader(io.BytesIO(raw))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    elif suffix == ".docx":
        try:
            from docx import Document
        except ImportError:
            raise HTTPException(400, "Word reader dependency missing. Reinstall requirements.txt.")
        doc = Document(io.BytesIO(raw))
        text = "\n".join(paragraph.text for paragraph in doc.paragraphs)
        for table in doc.tables:
            for row in table.rows:
                text += "\n" + " | ".join(cell.text for cell in row.cells)
    else:
        raise HTTPException(400, "Supported policy documents: PDF, DOCX, TXT, MD.")
    text = text.strip()
    if len(text) < 80:
        raise HTTPException(400, "Could not extract enough readable text. This may be a scanned PDF; OCR is not included yet.")
    if len(text) > 60000:
        text = text[:60000]
    return text


@app.post("/api/gateway/attachments/extract")
async def gateway_attachment_extract(file: UploadFile = File(...)):
    """Extract an uploaded prompt attachment into text for the PromptGuard scan."""
    filename = file.filename or "attachment"
    raw = await file.read()
    if len(raw) > 12 * 1024 * 1024:
        raise HTTPException(413, "Attachment is too large. Maximum size is 12 MB.")
    suffix = Path(filename).suffix.lower()
    if suffix in {".txt", ".md", ".csv", ".json"}:
        extracted = raw.decode("utf-8-sig", errors="replace")
    elif suffix in {".pdf", ".docx"}:
        extracted = _extract_policy_text(filename, raw)
    else:
        raise HTTPException(400, "Supported attachments: TXT, MD, CSV, JSON, PDF and DOCX.")
    if not extracted.strip():
        raise HTTPException(400, "No readable text was found in this attachment.")
    return {"filename": filename, "text": extracted[:60000]}


@app.post("/api/policies/document/preview")
def policy_document_preview(file: UploadFile = File(...), provider: str = Form(...), model: str = Form(...)):
    from . import providers
    filename = file.filename or "policy-document"
    text = _extract_policy_text(filename, file.file.read())
    instruction = f"""You are extracting candidate internal-control rules from a policy document.
Return ONLY valid JSON with shape {{\"policies\":[{{\"name\":string,\"description\":string,\"trigger_field\":string,\"trigger_operator\":string,\"trigger_value\":string,\"required_field\":string,\"required_operator\":string,\"required_value\":string,\"severity\":\"Critical|High|Medium|Low\",\"vigil_field\":string,\"confidence\":number,\"source_excerpt\":string,\"assumptions\":string}}]}}.
Operators allowed: gt,gte,lt,lte,equals,not_equals,is_true,is_false,not_empty,is_empty.
Only create a rule when the document states a testable trigger and a required condition that fit this two-condition schema. Do not invent thresholds or fields. Omit untestable or ambiguous controls. Use confidence 0-1. source_excerpt must be a short exact excerpt.
Document: \n{text}"""
    try:
        content = providers.complete(provider, model, [{"role": "user", "content": instruction}],
                                     system="Return strict JSON only.", utility=True, timeout=240)
        content = str(content).strip()
        if content.startswith("```"):
            content = content.split("\n",1)[-1].rsplit("```",1)[0].strip()
        parsed = json.loads(content)
        drafts = parsed.get("policies", []) if isinstance(parsed, dict) else []
    except Exception as exc:
        raise HTTPException(502, f"Policy extraction failed: {exc}")
    allowed = {"gt","gte","lt","lte","equals","not_equals","is_true","is_false","not_empty","is_empty"}
    valid=[]
    for item in drafts:
        if not isinstance(item, dict): continue
        required=["name","trigger_field","trigger_operator","trigger_value","required_field","required_operator","required_value"]
        if any(item.get(k) is None or str(item.get(k)).strip()=="" for k in required): continue
        if item["trigger_operator"] not in allowed or item["required_operator"] not in allowed: continue
        item.setdefault("description", "Extracted from uploaded policy document")
        item.setdefault("severity", "High"); item.setdefault("vigil_field", "amount")
        item["confidence"] = max(0,min(1,float(item.get("confidence",0.5))))
        valid.append(item)
    token=str(uuid.uuid4()); POLICY_DOCUMENT_DRAFTS[token]=valid
    return {"token":token,"filename":filename,"provider":provider,"model":model,"drafts":valid,"skipped":len(drafts)-len(valid),"message":f"Prepared {len(valid)} candidate rule(s). Review before approval."}


@app.post("/api/policies/document/commit")
async def policy_document_commit(token: str = Form(...), selected: str = Form(...), edits: str = Form("{}")):
    drafts=POLICY_DOCUMENT_DRAFTS.pop(token,None)
    if drafts is None: raise HTTPException(400,"Policy draft expired. Upload the document again.")
    try:
        indexes={int(x) for x in json.loads(selected)}
        edit_map=json.loads(edits)
    except Exception: raise HTTPException(400,"Invalid selected rule list.")
    now=datetime.now(timezone.utc).isoformat(); created=[]
    with db() as conn:
        for i,item in enumerate(drafts):
            if i not in indexes: continue
            item=dict(item); item.update(edit_map.get(str(i), {}))
            cur=conn.execute("""INSERT INTO policies(name,description,trigger_field,trigger_operator,trigger_value,required_field,required_operator,required_value,severity,vigil_field,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
              (item["name"],item.get("description",""),item["trigger_field"],item["trigger_operator"],str(item["trigger_value"]),item["required_field"],item["required_operator"],str(item["required_value"]),item.get("severity","High"),item.get("vigil_field","amount"),now))
            created.append(cur.lastrowid)
    if created: evaluate_decision_rows(policy_ids=created)
    return {"created":len(created),"message":f"Approved and created {len(created)} policy rule(s). Existing decisions were evaluated."}


@app.post("/api/manual/decision")
async def manual_decision(payload: dict[str, Any]):
    return store_decisions([payload], "Manual dashboard decision entry")

@app.get("/api/integration")
async def integration_details():
    # Intended for the local-only instance. Do not expose this endpoint on a public network.
    return {"endpoint": "/api/agent/decisions", "header": "X-Vigil-Key",
            "api_key": get_integration_key(), "local_only": True}


@app.post("/api/agent/decisions")
async def ingest_agent_decisions(request: Request, x_vigil_key: str | None = Header(default=None)):
    require_agent_key(x_vigil_key)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(400, "Request body must be valid JSON.")
    if isinstance(payload, dict) and isinstance(payload.get("decisions"), list):
        records = payload["decisions"]
    elif isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        records = [payload]
    else:
        raise HTTPException(400, "Send a decision object, an array of decisions, or {\"decisions\": [...]}.")
    if not records or not all(isinstance(item, dict) for item in records):
        raise HTTPException(400, "At least one decision object is required.")
    if len(records) > 1000:
        raise HTTPException(413, "Maximum 1,000 decisions per request.")
    return store_decisions(records, "Live agent ingestion")


@app.post("/api/policies/import/preview")
async def policy_import_preview(file: UploadFile = File(...)):
    name = file.filename or "policy-upload"
    raw = await file.read()
    try:
        if name.lower().endswith(".json"):
            parsed = json.loads(raw.decode("utf-8-sig"))
            records = parsed.get("policies", [parsed]) if isinstance(parsed, dict) else parsed
        elif name.lower().endswith(".csv"):
            records = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
        elif name.lower().endswith(".xlsx"):
            try:
                from openpyxl import load_workbook
            except ImportError:
                raise ValueError("Excel support is missing. Install requirements.txt again.")
            workbook = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            sheet = workbook.active
            values = list(sheet.iter_rows(values_only=True))
            if not values: raise ValueError("The workbook is empty.")
            headers = [str(v).strip() if v is not None else "" for v in values[0]]
            records = [dict(zip(headers, row)) for row in values[1:] if any(v is not None for v in row)]
        else:
            raise ValueError("Upload a .csv, .json, or .xlsx policy records file.")
        if not isinstance(records, list) or not records or not all(isinstance(x, dict) for x in records):
            raise ValueError("Policy file must contain a list of policy record objects.")
        if len(records) > 5000: raise ValueError("Maximum 5,000 policy records per import.")
    except (UnicodeDecodeError, json.JSONDecodeError, csv.Error, ValueError) as exc:
        raise HTTPException(400, str(exc))
    token = str(uuid.uuid4())
    POLICY_PREVIEWS[token] = records
    fields = ["name", "description", "trigger_field", "trigger_operator", "trigger_value",
              "required_field", "required_operator", "required_value", "severity", "vigil_field"]
    return {"token": token, "filename": name, "row_count": len(records),
            "headers": list(records[0].keys()), "standard_fields": fields, "sample": records[:3]}


@app.post("/api/policies/import/commit")
async def policy_import_commit(token: str = Form(...), mapping: str = Form(...)):
    records = POLICY_PREVIEWS.pop(token, None)
    if records is None: raise HTTPException(400, "Policy preview expired. Upload the file again.")
    try: field_map = json.loads(mapping)
    except json.JSONDecodeError: raise HTTPException(400, "Invalid policy column mapping.")
    required = ["name", "trigger_field", "trigger_operator", "trigger_value",
                "required_field", "required_operator", "required_value"]
    created, skipped, errors = [], 0, []
    now = datetime.now(timezone.utc).isoformat()
    with db() as conn:
        for idx, source in enumerate(records, start=1):
            item = {target: parse_value(source.get(source_col)) for target, source_col in field_map.items()
                    if source_col and source_col in source}
            missing = [field for field in required if item.get(field) is None or str(item.get(field)).strip() == ""]
            if missing:
                skipped += 1
                errors.append({"row": idx, "error": "Missing " + ", ".join(missing)})
                continue
            try:
                cur = conn.execute("""INSERT INTO policies(name,description,trigger_field,trigger_operator,trigger_value,
                    required_field,required_operator,required_value,severity,vigil_field,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (str(item["name"]), str(item.get("description", "")), str(item["trigger_field"]),
                     str(item["trigger_operator"]), str(item["trigger_value"]), str(item["required_field"]),
                     str(item["required_operator"]), str(item["required_value"]), str(item.get("severity", "High")),
                     str(item.get("vigil_field", "amount")), now))
                created.append(cur.lastrowid)
            except sqlite3.Error as exc:
                skipped += 1
                errors.append({"row": idx, "error": str(exc)})
    if created:
        evaluate_decision_rows(policy_ids=created)
    return {"created": len(created), "skipped": skipped, "errors": errors[:25],
            "message": f"Created {len(created)} policies; skipped {skipped} rows. Imported policies were applied to existing decisions."}


@app.post("/api/audit/{evaluation_id}/review")
async def review_finding(evaluation_id: int, payload: dict[str, Any]):
    status = payload.get("status", "Unreviewed")
    note = str(payload.get("note", ""))[:2000]
    if status not in {"Unreviewed", "Confirmed violation", "Not a violation", "Needs investigation"}:
        raise HTTPException(400, "Invalid review status")
    with db() as conn:
        cur = conn.execute("UPDATE evaluations SET review_status=?, review_note=? WHERE id=?", (status, note, evaluation_id))
        if cur.rowcount == 0: raise HTTPException(404, "Finding not found")
    return {"message": "Review saved."}


@app.get("/api/audit")
async def get_audit(limit: int = 500):
    with db() as conn:
        rows = conn.execute("""SELECT e.id AS evaluation_id,d.id,d.decision_id,d.agent_name,d.timestamp,d.action,d.amount,d.currency,p.name AS policy_name,p.severity,e.result,e.explanation,e.exposure,e.policy_version,e.review_status,e.review_note
            FROM evaluations e JOIN decisions d ON d.id=e.decision_row_id JOIN policies p ON p.id=e.policy_id
            ORDER BY e.id DESC LIMIT ?""", (max(1, min(limit, 2000)),)).fetchall()
        counts = conn.execute("SELECT COUNT(*) AS decisions FROM decisions").fetchone()
        violations = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(exposure),0) AS exposure FROM evaluations WHERE result='Violation'").fetchone()
        imports = conn.execute("SELECT id,filename,row_count,created_at FROM import_batches ORDER BY created_at DESC LIMIT 10").fetchall()
    return {"rows": [dict(r) for r in rows], "decision_count": counts["decisions"], "violation_count": violations["n"], "exposure": violations["exposure"], "imports": [dict(r) for r in imports]}
