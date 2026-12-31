"""Practice ERP with made-up data. python -m uvicorn demo_erp:app --port 8002"""
import os, time
from urllib.parse import quote
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse

app = FastAPI()
TOKEN = os.getenv("DEMO_ERP_TOKEN", "demo-token")
AP = [("2595", "Northwind Paper", 4850, "2027-01-08"), ("8143", "City Power & Light", 612.40, "2027-01-04"),
      ("3067", "Harbor Freight Co", 12780, "2027-01-15"), ("9412", "Maple IT Services", 940, "2027-01-11"),
      ("5728", "Green Valley Cleaning", 385, "2026-12-30"), ("1386", "Summit Insurance", 2310, "2027-01-20")]
PAY = [("John Henry", "Operations lead", 3450), ("Maria Alvarez", "Bookkeeper", 2875),
       ("Devon Brooks", "Technician", 2240), ("Priya Raman", "Sales manager", 4120), ("Samuel Okafor", "Driver", 1980)]
ITEMS = {i: {"id": i, "type": "bill", "party": v, "amount": a, "detail": "Due " + d} for i, v, a, d in AP}
ITEMS |= {n: {"id": n, "type": "payroll", "party": n, "amount": a, "detail": r} for n, r, a in PAY}
for item in ITEMS.values():
    item.update(status="pending", preparer="sam", approver="", decided_at="")


def decide(item_id, decision, by, manager):
    item = ITEMS.get(item_id)
    if not item or item["status"] != "pending" or decision not in {"approved", "denied"}:
        raise HTTPException(409, "That item is not pending.")
    item.update(status=decision, approver=by, manager_approval=manager, decided_at=str(time.time()))
    return item


def auth(header):
    if header != f"Bearer {TOKEN}":
        raise HTTPException(401, "Bad token.")


@app.get("/items")
def items(authorization: str = Header("")):
    auth(authorization)
    return list(ITEMS.values())


@app.post("/items/{item_id}")
def post(item_id: str, data: dict, authorization: str = Header("")):
    auth(authorization)
    return decide(item_id, data.get("decision"), data.get("by"), bool(data.get("manager_approval")))


@app.get("/", response_class=HTMLResponse)
def page(tab: str = "bill"):
    tab = "payroll" if tab == "payroll" else "bill"
    head = ["Employee", "Role", "Gross pay"] if tab == "payroll" else ["Payment", "Vendor", "Amount"]
    rows = ""
    for i in (x for x in ITEMS.values() if x["type"] == tab):
        first, second = (i["party"], i["detail"]) if tab == "payroll" else (f"#{i['id']}", f"{i['party']}<small>{i['detail']}</small>")
        action = "".join(f"<form method=post action='/ui/{quote(i['id'])}/{d}'><button>{t}</button></form>"
                         for d, t in (("approved", "Approve"), ("denied", "Deny"))) if i["status"] == "pending" else i["approver"]
        rows += f"<tr><td>{first}<td>{second}<td>${i['amount']:,.2f}<td class={i['status']}>{i['status'].title()}<td>{action}"
    tabs = "".join(f"<a class='{'on' if k == tab else ''}' href='/?tab={k}'>{v}</a>"
                   for k, v in (("bill", "Accounts payable"), ("payroll", "Payroll")))
    return f"""<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=4><title>Demo ERP</title><style>
body{{font:14px system-ui;margin:32px;background:#f6f7f9;color:#1c1c22}}nav a{{padding:8px 16px;text-decoration:none;color:#555}}
nav a.on{{border-bottom:2px solid #2451c4;color:#2451c4}}table{{width:100%;border-collapse:collapse;background:#fff;margin-top:12px}}
td,th{{padding:12px;text-align:left;border-bottom:1px solid #e5e5ea}}small{{display:block;color:#777}}form{{display:inline;margin-right:6px}}
.approved{{color:#197a43}}.denied{{color:#b23a1e}}</style><main id=erp><h1>Demo ERP</h1><p>Made-up data. Resets on restart.</p><nav>{tabs}</nav>
<table><tr>{''.join(f'<th>{h}' for h in head)}<th>Status<th>Action / by{rows}</table></main>"""


@app.post("/ui/{item_id}/{decision}")
def ui(item_id: str, decision: str):
    kind = decide(item_id, decision, "erp-user", False)["type"]
    return RedirectResponse(f"/?tab={kind}", 303)
