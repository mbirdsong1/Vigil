"""Routes for the chat page, the model connections and the scan-only page."""
from __future__ import annotations

import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import providers
from .decisions import queue_capture
from .gateway import _log_interaction, _log_prompt_event
from .promptguard_engine import analyze_output, analyze_prompt

router = APIRouter(prefix="/api")

# Used only when content storage is off, so a conversation keeps its context until restart.
_memory: dict[str, list[dict[str, str]]] = {}
HIDDEN = "[content storage disabled]"
WITHHELD = "PromptGuard withheld this reply because it appears to contain a secret."


def _db():
    from .app import db
    return db()


def _own(conversation_id: str, request: Request) -> None:
    """Chats are private to the person who started them."""
    from .enterprise import _user
    with _db() as conn:
        row = conn.execute("SELECT owner FROM conversations WHERE id=?", (conversation_id,)).fetchone()
    if row and row["owner"] != _user(request)["name"]:
        raise HTTPException(404, "Conversation not found")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _store() -> bool:
    return os.getenv("VIGIL_STORE_LLM_CONTENT", "true").lower() not in {"0", "false", "no"}


class ChatRequest(BaseModel):
    provider: str
    model: str = Field(min_length=1)
    text: str = Field(default="", max_length=100_000)
    attachment_name: str = ""
    attachment_text: str = Field(default="", max_length=60_000)
    conversation_id: str | None = None


class ScanRequest(BaseModel):
    text: str = Field(default="", max_length=100_000)
    attachment_name: str = ""
    attachment_text: str = Field(default="", max_length=60_000)
    provider: str = ""
    model: str = ""


class ProviderSettings(BaseModel):
    api_key: str | None = None
    base_url: str | None = None


def _full_prompt(text: str, name: str, attachment: str) -> str:
    prompt = text.strip()
    if attachment:
        prompt = (prompt + "\n\n" if prompt else "") + f"[Attached file: {name}]\n{attachment}"
    if not prompt:
        raise HTTPException(400, "Enter a prompt or attach a file.")
    return prompt


def _scan(prompt: str, provider: str, model: str) -> dict[str, Any]:
    complete = None
    if provider and model:
        def complete(system: str, user: str) -> str:
            return providers.complete(provider, model, [{"role": "user", "content": user}],
                                      system=system, utility=True, timeout=90)
    return analyze_prompt(prompt, complete)


def _reasons(scan: dict[str, Any]) -> str:
    ai = scan["explanation"]["ai"].get("reason", "")
    cats = ", ".join(c.replace("_", " ") for c in scan["categories"])
    return ". ".join(x for x in (cats.capitalize(), ai) if x) or "The risk score crossed the block threshold."


@router.get("/providers")
def get_providers():
    """Connection state and models for every provider. Keys are never returned."""
    def one(item):
        pid, spec = item
        base, key = providers.config(pid)
        info = {"id": pid, "label": spec["label"], "local": spec["local"], "has_key": bool(key),
                "key_hint": f"…{key[-4:]}" if key and not spec["local"] else "",
                "base_url": base if spec.get("base_env") else "", "models": [], "error": ""}
        try:
            info["models"] = providers.list_models(pid)
        except providers.ProviderError as exc:
            info["error"] = str(exc)
        return info
    with ThreadPoolExecutor(max_workers=5) as pool:
        return list(pool.map(one, providers.PROVIDERS.items()))


@router.put("/providers/{provider}")
def put_provider(provider: str, settings: ProviderSettings):
    base_url = settings.base_url
    if base_url and not base_url.startswith(("http://", "https://")):
        raise HTTPException(400, "The server address must start with http:// or https://")
    try:
        providers.save(provider, settings.api_key, base_url)
    except providers.ProviderError as exc:
        raise HTTPException(404, str(exc))
    return {"message": "Saved."}


@router.get("/conversations")
def conversations(request: Request):
    from .enterprise import _user
    with _db() as conn:
        rows = conn.execute("SELECT * FROM conversations WHERE owner=? ORDER BY updated_at DESC LIMIT 200",
                            (_user(request)["name"],)).fetchall()
    return [dict(r) for r in rows]


@router.get("/conversations/{conversation_id}")
def conversation(conversation_id: str, request: Request):
    _own(conversation_id, request)
    with _db() as conn:
        head = conn.execute("SELECT * FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        if not head:
            raise HTTPException(404, "Conversation not found")
        rows = conn.execute("""SELECT m.*, i.decision_status, i.decision_note FROM chat_messages m
            LEFT JOIN llm_interactions i ON i.id=m.interaction_id WHERE m.conversation_id=? ORDER BY m.id""",
                            (conversation_id,)).fetchall()
    return {**dict(head), "messages": [dict(r) for r in rows]}


@router.post("/conversations/{conversation_id}/pin")
def pin(conversation_id: str, request: Request):
    _own(conversation_id, request)
    with _db() as conn:
        conn.execute("UPDATE conversations SET pinned=1-pinned WHERE id=?", (conversation_id,))
    return {"message": "Updated."}


@router.delete("/conversations/{conversation_id}")
def delete(conversation_id: str, request: Request):
    """Removes the chat from the sidebar. Scan logs and decisions are audit records and stay."""
    _own(conversation_id, request)
    with _db() as conn:
        conn.execute("DELETE FROM chat_messages WHERE conversation_id=?", (conversation_id,))
        conn.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
    _memory.pop(conversation_id, None)
    return {"message": "Deleted."}


@router.post("/chat")
def chat(req: ChatRequest, request: Request):
    from .enterprise import _user
    from .erp_link import command
    if req.conversation_id:
        _own(req.conversation_id, request)
    answer = None if req.attachment_text else command(req.text, _user(request))
    if answer is not None:
        cid = req.conversation_id or str(uuid.uuid4())
        with _db() as conn:
            conn.execute("INSERT OR IGNORE INTO conversations(id,title,pinned,created_at,updated_at,owner) VALUES(?,?,0,?,?,?)",
                         (cid, "ERP actions", _now(), _now(), _user(request)["name"]))
            for role, text in (("user", req.text), ("assistant", answer)):
                conn.execute("""INSERT INTO chat_messages(conversation_id,role,content,display,model,status,excluded,
                    created_at) VALUES(?,?,?,?,'ERP','completed',1,?)""", (cid, role, text, text, _now()))
        return {"conversation_id": cid, "status": "completed", "reply": answer, "scan": {"degraded": False}}
    if req.provider not in providers.PROVIDERS:
        raise HTTPException(400, "Choose a model first.")
    prompt = _full_prompt(req.text, req.attachment_name, req.attachment_text)
    conversation_id = req.conversation_id or str(uuid.uuid4())
    with _db() as conn:
        exists = conn.execute("SELECT 1 FROM conversations WHERE id=?", (conversation_id,)).fetchone()
        history = [dict(r) for r in conn.execute(
            "SELECT role,content FROM chat_messages WHERE conversation_id=? AND excluded=0 ORDER BY id",
            (conversation_id,)).fetchall()]
    if not _store():
        history = _memory.get(conversation_id, [])

    trace_id, request_id = str(uuid.uuid4()), "chat-" + uuid.uuid4().hex
    started = time.perf_counter()
    elapsed = lambda: int((time.perf_counter() - started) * 1000)
    scan = _scan(prompt, req.provider, req.model)
    event_id = _log_prompt_event(trace_id, prompt, scan, req.model, req.provider)

    answer, status, output_scan, notice = "", "completed", None, ""
    if scan["decision"] == "block":
        status, notice = "blocked_input", f"PromptGuard rejected this prompt. {_reasons(scan)}"
    else:
        try:
            answer = providers.complete(req.provider, req.model, history + [{"role": "user", "content": prompt}])
            output_scan = analyze_output(answer, providers.saved_secrets())
            if output_scan["decision"] == "block":
                status, notice = "blocked_output", WITHHELD
        except providers.ProviderError as exc:
            status, notice = "provider_error", str(exc)

    interaction_id = _log_interaction(trace_id, event_id, prompt, answer, req.model, req.provider,
                                      status, output_scan, elapsed(), request_id)
    ok = status == "completed"
    reply = answer if ok else notice
    shown = req.text.strip() or f"Attached {req.attachment_name}"
    store = _store()
    with _db() as conn:
        if not exists:
            title = " ".join(shown.split())[:60] if store else "Private chat"
            conn.execute("INSERT INTO conversations(id,title,pinned,created_at,updated_at,owner) VALUES(?,?,0,?,?,?)",
                         (conversation_id, title, _now(), _now(), _user(request)["name"]))
        conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (_now(), conversation_id))
        insert = """INSERT INTO chat_messages(conversation_id,role,content,display,attachment,model,provider,status,
                    scan_decision,scan_score,excluded,interaction_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"""
        # Rejected and failed turns stay visible but are never sent to a model again.
        conn.execute(insert, (conversation_id, "user", prompt if store else HIDDEN, shown if store else HIDDEN,
                              req.attachment_name, req.model, req.provider, status, scan["decision"],
                              scan["score"], int(not ok), interaction_id, _now()))
        conn.execute(insert, (conversation_id, "assistant", reply if store or not ok else HIDDEN,
                              reply if store or not ok else HIDDEN, "", req.model, req.provider, status,
                              None, None, int(not ok), interaction_id, _now()))
    if ok:
        if not store:
            _memory[conversation_id] = history + [{"role": "user", "content": prompt},
                                                  {"role": "assistant", "content": answer}]
        context = "\n".join(f"{m['role']}: {m['content']}" for m in history[-6:])
        queue_capture(interaction_id, trace_id, req.provider, req.model, prompt, answer, context)
    return {"conversation_id": conversation_id, "interaction_id": interaction_id, "status": status,
            "reply": reply, "scan": {"decision": scan["decision"], "score": scan["score"],
                                     "degraded": scan["degraded"]}}


@router.post("/scan")
def scan_only(req: ScanRequest):
    """Check a prompt or file without sending it to a model for an answer."""
    prompt = _full_prompt(req.text, req.attachment_name, req.attachment_text)
    provider = req.provider if req.provider in providers.PROVIDERS else ""
    model = req.model if provider else ""
    started = time.perf_counter()
    result = _scan(prompt, provider, model)
    trace_id = str(uuid.uuid4())
    logged = (provider or "local rules", model or "no model")
    event_id = _log_prompt_event(trace_id, prompt, result, logged[1], logged[0])
    status = "blocked_input" if result["decision"] == "block" else "scan_only"
    interaction_id = _log_interaction(trace_id, event_id, prompt, "", logged[1], logged[0], status, None,
                                      int((time.perf_counter() - started) * 1000), "scan-" + uuid.uuid4().hex)
    return {"interaction_id": interaction_id, "trace_id": trace_id, **result}


@router.get("/decisions")
def recorded_decisions(limit: int = 50):
    with _db() as conn:
        rows = conn.execute("""SELECT d.id,d.decision_id,d.agent_name,d.action,d.decision_type,d.amount,d.reasoning,
            d.created_at, SUM(e.result='Violation') AS violations, COUNT(e.id) AS checks FROM decisions d
            LEFT JOIN evaluations e ON e.decision_row_id=d.id GROUP BY d.id ORDER BY d.id DESC LIMIT ?""",
                            (max(1, min(limit, 500)),)).fetchall()
    return [dict(r) for r in rows]
