"""Live ERP connections: sync decisions into Vigil and act on the ERP from chat."""
import os, re, threading, time, uuid
from datetime import datetime, timezone
from types import SimpleNamespace
import requests
from . import enterprise


def _call(method, url, **kw):
    r = requests.request(method, url, timeout=20, **kw)
    r.raise_for_status()
    return r.json()


class Demo:
    name = "DemoBooks"

    def _req(self, method, path, **kw):
        base = os.getenv("DEMO_ERP_URL", "http://127.0.0.1:8002")
        head = {"Authorization": "Bearer " + os.getenv("DEMO_ERP_TOKEN", "demo-token")}
        return _call(method, base + path, headers=head, **kw)

    def items(self):
        return self._req("GET", "/items")

    def decide(self, item_id, decision, by, manager):
        self._req("POST", f"/items/{item_id}", json={"decision": decision, "by": by, "manager_approval": manager})


class Xero:
    """Supplier bills only. Needs a current OAuth access token; approval is the only write."""
    name = "Xero"
    url = "https://api.xero.com/api.xro/2.0/Invoices"

    def _head(self):
        return {"Authorization": "Bearer " + os.environ["XERO_ACCESS_TOKEN"],
                "Xero-tenant-id": os.environ["XERO_TENANT_ID"], "Accept": "application/json"}

    def items(self):
        data = _call("GET", self.url, headers=self._head(),
                     params={"where": 'Type=="ACCPAY"', "Statuses": "DRAFT,SUBMITTED,AUTHORISED,PAID"})
        return [{"id": x["InvoiceID"], "type": "bill", "party": x.get("Contact", {}).get("Name"), "amount": x["Total"],
                 "status": "approved" if x["Status"] in {"AUTHORISED", "PAID"} else "pending"} for x in data["Invoices"]]

    def decide(self, item_id, decision, by, manager):
        if decision != "approved":
            raise ValueError("Reject or void bills inside Xero.")
        _call("POST", f"{self.url}/{item_id}", headers=self._head(), json={"InvoiceID": item_id, "Status": "AUTHORISED"})


def system():
    return Xero() if os.getenv("ERP_SYSTEM") == "xero" else Demo()


def record(erp, item, event):
    return {**item, "erp": erp.name, "company": "main", "document": item["id"], "event": event,
            "vendor": item.get("party"), "decision_type": item["type"], "event_id": item.get("decided_at", ""),
            "timestamp": datetime.now(timezone.utc).isoformat()}


STATE = {"synced": "", "ok": False}


def sync():
    erp = system()
    done = [record(erp, i, i["status"]) for i in erp.items() if i["status"] != "pending"]
    if done:
        enterprise.erp_events({"events": done}, SimpleNamespace(state=SimpleNamespace(team="finance")))


def overview():
    erp = system()
    try:
        pending = [i for i in erp.items() if i["status"] == "pending"]
    except Exception:
        pending, STATE["ok"] = [], False
    with enterprise._db() as conn:
        q = lambda sql: [dict(r) for r in conn.execute(sql, (f"ERP {erp.name}",)).fetchall()]
        return {"erp": erp.name, "connected": STATE["ok"], "synced": STATE["synced"], "pending": pending,
                "alerts": q("""SELECT d.decision_id, d.amount, e.explanation FROM evaluations e JOIN decisions d
                    ON d.id=e.decision_row_id WHERE d.agent_name=? AND e.result='Violation'
                    AND e.review_status IN ('Unreviewed','Needs investigation') ORDER BY e.id DESC LIMIT 6"""),
                "recent": q("""SELECT decision_id, action, amount, created_at FROM decisions
                    WHERE agent_name=? ORDER BY id DESC LIMIT 6""")}


def _loop():
    while True:
        try:
            sync()
            STATE.update(ok=True, synced=datetime.now(timezone.utc).isoformat())
        except Exception as exc:
            STATE["ok"] = False  # The ERP being offline must not stop the app.
            print("ERP sync failed:", type(exc).__name__)
        time.sleep(5)


if os.getenv("ERP_SYSTEM"):
    threading.Thread(target=_loop, daemon=True).start()


BY_NUMBER = r"\s*(approve|deny)\s*(?:payment\s*)?#\s*([\w-]+)\s*\.?\s*"
BY_NAME = r"\s*(approve|deny)\s+((?!(?:the|this|that|a|an|my|our)\b)[a-z'-]+(?: [a-z'-]+){1,2})\s*\.?\s*"


def command(text, user):
    """Exact commands only, handled here without any model, so ERP data is not sent to an AI provider."""
    pending = re.fullmatch(r"\s*show pending\s*", text, re.I)
    m = re.fullmatch(BY_NUMBER, text, re.I) or re.fullmatch(BY_NAME, text, re.I)
    if not (m or pending) or not os.getenv("ERP_SYSTEM"):
        return None
    if user["role"] not in {"reviewer", "admin"}:
        return "Your role cannot view or act on ERP items."
    try:
        erp = system()
        items = erp.items()
        if pending:
            return "\n\n".join((f"#{i['id']} " if i["type"] == "bill" else "") + f"{i['party']}: ${i['amount']:,.2f}"
                               for i in items if i["status"] == "pending") or "Nothing is pending."
        verb, wanted = m[1].lower(), m[2].lower()
        item = next((i for i in items if i["id"].lower() == wanted), None)
        label = f"#{item['id']}" if item and item["type"] == "bill" else (item or {}).get("id", m[2])
        if not item:
            return f"No ERP item matches {m[2]}. Type: show pending"
        if item["status"] != "pending":
            return f"{label} is already {item['status']}."
        decision, manager = "approved" if verb == "approve" else "denied", user["role"] == "admin"
        check = {"verdict": "allow", "reasons": []}
        if verb == "approve":
            check = enterprise.check({**record(erp, item, decision), "approver": user["name"], "manager_approval": manager},
                                     SimpleNamespace(state=SimpleNamespace(team="finance")))
        why = "\n\n".join(check["reasons"])
        if check["verdict"] == "block" or (check["verdict"] == "approve" and not manager):
            return f"NOT APPROVED. {label} was not sent to {erp.name}. Policy result: {check['verdict']}.\n\n{why}"
        erp.decide(item["id"], decision, user["name"], manager)
    except Exception as exc:
        return f"The ERP request failed ({type(exc).__name__}). Check the ERP before trying again."
    alert = f"\n\n**POLICY ALERT**\n\n{why}" if why else ""
    try:
        sync()
    except Exception:
        return f"{label} was {decision} in the ERP, but not yet recorded here. Sync will retry.{alert}"
    return f"{label} (${item['amount']:,.2f}) was {decision} in {erp.name} and recorded.{alert}"
