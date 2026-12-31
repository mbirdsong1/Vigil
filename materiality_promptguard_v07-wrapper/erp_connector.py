"""Send an ERP CSV export to Vigil and reconcile it. Reads the file only.

python erp_connector.py export.csv --erp SAP --company 1000 --map document=DocNo,amount=Amount,event=Status
Set VIGIL_APP_KEY to a key from Users & keys.
"""
import argparse, csv, os, requests

p = argparse.ArgumentParser()
p.add_argument("file"); p.add_argument("--erp", required=True); p.add_argument("--company", required=True)
p.add_argument("--map", default=""); p.add_argument("--url", default="http://127.0.0.1:8000")
a = p.parse_args()
names = dict(pair.split("=", 1) for pair in a.map.split(",") if pair)
events = []
with open(a.file, encoding="utf-8-sig", newline="") as fh:
    for row in csv.DictReader(fh):
        row.update({ours: row.get(theirs) for ours, theirs in names.items()})
        events.append({**row, "erp": a.erp, "company": a.company})
head = {"Authorization": "Bearer " + os.environ["VIGIL_APP_KEY"]}


def post(path, body):
    r = requests.post(a.url + path, json=body, headers=head, timeout=300)
    if not r.ok:
        raise SystemExit(r.text)
    return r.json()


for i in range(0, len(events), 500):
    print(post("/api/erp/events", {"events": events[i:i + 500]}))
docs = {e["document"]: max(float(x["amount"]) for x in events if x["document"] == e["document"]) for e in events}
print(post("/api/erp/reconcile", {"erp": a.erp, "company": a.company, "count": len(docs), "total": sum(docs.values())}))
