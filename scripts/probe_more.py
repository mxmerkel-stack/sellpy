#!/usr/bin/env python3
"""Temporär: welche zusätzlichen Daten liefert Sellpy?"""
import json, sys, re
from pathlib import Path
from collections import Counter
from playwright.sync_api import sync_playwright
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_sellpy as F

out = {"ops": {}, "links": [], "notes": {}}
KEY = re.compile(r"balance|payout|credit|subscri|first|member|abo|fee|shipping|freight|plan|bag", re.I)
def walk(o, path, acc, depth=0):
    if depth > 7: return
    if isinstance(o, dict):
        for k, v in o.items():
            p = f"{path}.{k}"
            if KEY.search(k): acc[p] = json.dumps(v, ensure_ascii=False)[:160]
            walk(v, p, acc, depth + 1)
    elif isinstance(o, list):
        for v in o[:2]: walk(v, path + "[]", acc, depth + 1)

with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    ctx = b.new_context(locale="de-DE", timezone_id="Europe/Berlin", viewport={"width": 1280, "height": 900},
                        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")
    page = ctx.new_page(); session = {}; cur = {"u": ""}
    def on_req(r):
        t = r.headers.get("x-parse-session-token")
        if t and not session: session.update(token=t, app=r.headers.get("x-parse-application-id"))
    def on_resp(r):
        if "graphql" not in r.url: return
        try: body = r.text(); req = r.request.post_data or ""
        except Exception: return
        m = re.search(r'"operationName":"(\w+)"', req); op = m.group(1) if m else "?"
        try: j = json.loads(body)
        except Exception: return
        acc = {}; walk(j, "", acc)
        if acc: out["ops"].setdefault(cur["u"] + " :: " + op, {}).update(acc)
    page.on("request", on_req); page.on("response", on_resp)
    F.login(page)
    for path in ["/sales", "/profile", "/my-sellpy", "/first", "/sellpy-first", "/membership"]:
        cur["u"] = path
        try:
            page.goto(F.BASE + path, wait_until="domcontentloaded", timeout=40000); page.wait_for_timeout(5000)
            out["links"] += [path + " -> " + h for h in page.eval_on_selector_all("a[href]", "els=>els.map(e=>e.getAttribute('href'))") if re.search(r"first|member|profile|account|sales|payout|balance|credit|abo", h or "", re.I)][:15]
        except Exception as e: out["notes"][path] = str(e)[:80]
    s = F.Sellpy(page, session["token"], session["app"])
    uid = s.q("query { currentUser { objectId } }")["data"]["currentUser"]["objectId"]
    # 1) optionale Artikelfelder
    stats = {}
    for f in ["paidAt", "putOnShelfAt", "assortedAt", "donateAfter", "updatedAt", "createdAt"]:
        r = s.q("query { items(first: 1) { edges { node { objectId %s } } } }" % f, allow_errors=True)
        stats[f] = "ok" if not r.get("errors") else "fehlt"
    out["item_fields"] = stats
    fields = [f for f, v in stats.items() if v == "ok"]
    items = s.pages("""query I($uid: ID!, $first: Int, $after: String) {
      items(where: {user: {have: {objectId: {equalTo: $uid}}}}, first: $first, after: $after, order: [createdAt_DESC]) {
        pageInfo { hasNextPage endCursor } edges { node { objectId createdAt itemStatus %s bag { objectId } } } } }""" % " ".join(fields), "items", {"uid": uid})
    nn = {}
    for f in fields:
        c = Counter((i.get("itemStatus"), i.get(f) is not None) for i in items); nn[f] = {f"{k[0]}:{'gesetzt' if k[1] else 'leer'}": v for k, v in c.items()}
    out["item_nonnull"] = nn
    out["online_sample"] = [{k: i.get(k) for k in fields + ["objectId"]} for i in items if i.get("itemStatus") == "utlagd"][:10]
    out["donated_sample"] = [{k: i.get(k) for k in fields + ["itemStatus"]} for i in items if i.get("itemStatus") in ("skänkt", "skänktDirekt")][:6]
    # 2) reservierte Buchungen
    for q in ['query { reservedBalanceTransactions(first: 200) { count edges { node { objectId type delta createdAt settledAt item { objectId } sale { objectId } } } } }',
              'query { reservedBalanceTransactions(first: 3) { edges { node { objectId type delta createdAt } } } }']:
        r = s.q(q, allow_errors=True)
        out["reserved"] = json.dumps(r, ensure_ascii=False)[:1800]
        if not r.get("errors"):
            edges = ((r.get("data") or {}).get("reservedBalanceTransactions") or {}).get("edges", [])
            out["reserved_summary"] = {"n": len(edges), "types": dict(Counter(e["node"]["type"] for e in edges)),
                                       "sum": round(sum(e["node"]["delta"]["amount"] for e in edges) / 100, 2) if edges and isinstance(edges[0]["node"].get("delta"), dict) else None}
            break
    # 3) Bestellungen: Versand/Rabatte
    orders = s.pages("""query O($uid: ID!, $first: Int, $after: String) {
      orders(where: {user: {have: {objectId: {equalTo: $uid}}}}, first: $first, after: $after, order: createdAt_DESC) {
        pageInfo { hasNextPage endCursor } edges { node { objectId createdAt status orderPayment freightPayment isFastHandling datePaid dateDelivered } } } }""", "orders", {"uid": uid})
    out["orders_n"] = len(orders)
    out["orders_sample"] = orders[:3]
    tot = Counter(); cnt = Counter()
    for o in orders[:25]:
        r = s.q("query L($id: ID!) { fetchLineItemsByOrder(orderId: $id) { type amountIncludingTax discountAmount } }", {"id": o["objectId"]}, allow_errors=True)
        for li in (r.get("data") or {}).get("fetchLineItemsByOrder") or []:
            tot[li["type"]] += (li.get("amountIncludingTax") or 0) / 100 if isinstance(li.get("amountIncludingTax"), (int, float)) else 0
            cnt[li["type"]] += 1
    out["lineitem_types"] = {k: {"n": cnt[k], "sum_eur": round(tot[k], 2)} for k in cnt}
    # 4) Guthaben/Abo (Raten)
    for name, q in {"credit": 'query { currentUserCredit(currency: "EUR") }',
                    "me_fields": 'query { currentUser { objectId createdAt } }'}.items():
        out["notes"][name] = json.dumps(s.q(q, allow_errors=True))[:300]
    b.close()
Path("data").mkdir(exist_ok=True)
Path("data/probe.json").write_text(json.dumps(out, ensure_ascii=False))
print("ops", len(out["ops"]), "links", len(out["links"]))
