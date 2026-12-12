#!/usr/bin/env python3
"""Temporär 2: First-Abo, Guthaben, Positionen, Laufzeiten."""
import json, sys, re, statistics
from pathlib import Path
from collections import Counter
from datetime import datetime
from playwright.sync_api import sync_playwright
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_sellpy as F

out = {"ops": {}, "notes": {}}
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
        if op in ("currentUser", "profileQuery"): return
        out["ops"][cur["u"] + " :: " + op] = {"req": req[:700], "resp": re.sub(r"\s+", " ", body)[:1800]}
    page.on("request", on_req); page.on("response", on_resp)
    F.login(page)
    for path in ["/first", "/credit/balance", "/sales"]:
        cur["u"] = path
        try:
            page.goto(F.BASE + path, wait_until="domcontentloaded", timeout=40000); page.wait_for_timeout(6000)
            out["notes"][path + "_text"] = re.sub(r"\s+", " ", page.inner_text("body"))[:1400]
        except Exception as e: out["notes"][path] = str(e)[:80]
    s = F.Sellpy(page, session["token"], session["app"])
    uid = s.q("query { currentUser { objectId } }")["data"]["currentUser"]["objectId"]
    items = s.pages("""query I($uid: ID!, $first: Int, $after: String) {
      items(where: {user: {have: {objectId: {equalTo: $uid}}}}, first: $first, after: $after, order: [createdAt_DESC]) {
        pageInfo { hasNextPage endCursor } edges { node { objectId createdAt itemStatus putOnShelfAt assortedAt donateAfter updatedAt bag { objectId } } } } }""", "items", {"uid": uid})
    P = lambda x: datetime.fromisoformat(x.replace("Z", "+00:00"))
    life = [(P(i["updatedAt"]) - P(i["putOnShelfAt"])).days for i in items if i["itemStatus"] == "skänkt" and i.get("putOnShelfAt")]
    out["donate_after_set"] = sum(1 for i in items if i.get("donateAfter"))
    out["life_skankt_days"] = sorted(life)
    sold = [(P(i["updatedAt"]) - P(i["putOnShelfAt"])).days for i in items if i["itemStatus"] == "betald" and i.get("putOnShelfAt")]
    out["life_sold_days"] = {"median": statistics.median(sold) if sold else None, "max": max(sold) if sold else None}
    out["shelf_vs_assorted_days"] = sorted((P(i["putOnShelfAt"]) - P(i["assortedAt"])).days for i in items if i.get("putOnShelfAt"))[::12]
    # Bag -> erste Online-Stellung (Durchlaufzeit)
    bags = s.pages("""query G($uid: ID!, $first: Int, $after: String) { bags(where: {user: {have: {objectId: {equalTo: $uid}}}}, first: $first, after: $after, order: createdAt_DESC) {
      pageInfo { hasNextPage endCursor } edges { node { objectId createdAt status region } } } }""", "bags", {"uid": uid})
    first_on = {}
    for i in items:
        bid = (i.get("bag") or {}).get("objectId")
        if bid and i.get("putOnShelfAt"): first_on[bid] = min(first_on.get(bid, "9"), i["putOnShelfAt"])
        if bid and i.get("assortedAt"): out.setdefault("assorted", {}).setdefault(bid, i["assortedAt"]); out["assorted"][bid] = min(out["assorted"][bid], i["assortedAt"])
    out["bag_timing"] = [{"bag": b_["createdAt"][:10], "status": b_["status"], "assorted": (out.get("assorted", {}).get(b_["objectId"]) or "")[:10], "first_online": (first_on.get(b_["objectId"]) or "")[:10]} for b_ in bags]
    out.pop("assorted", None)
    # Positionen
    orders = s.pages("""query O($uid: ID!, $first: Int, $after: String) { orders(where: {user: {have: {objectId: {equalTo: $uid}}}}, first: $first, after: $after, order: createdAt_DESC) {
      pageInfo { hasNextPage endCursor } edges { node { objectId createdAt } } } }""", "orders", {"uid": uid})
    li = []
    for o in orders[:4]:
        r = s.q("query L($id: ID!) { fetchLineItemsByOrder(orderId: $id) { type amountIncludingTax discountAmount } }", {"id": o["objectId"]}, allow_errors=True)
        li.append(((r.get("data") or {}).get("fetchLineItemsByOrder") or [])[:6])
    out["lineitems_sample"] = li
    b.close()
Path("data").mkdir(exist_ok=True)
Path("data/probe.json").write_text(json.dumps(out, ensure_ascii=False))
print("ops", len(out["ops"]))
