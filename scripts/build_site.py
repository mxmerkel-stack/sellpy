#!/usr/bin/env python3
"""Bereitet data/sellpy.json für das Dashboard auf und baut dist/index.html (noch unverschlüsselt)."""
import json
import os
import re
import shutil
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data"))
DIST = Path(os.environ.get("DIST_DIR", ROOT / "dist"))

STATUS = {
    "utlagd": "Online", "betald": "Verkauft", "såld": "Verkauft", "vilande": "Pausiert", "skänkt": "Gespendet",
    "awaitingApproval": "Wartet auf Freigabe", "awaitingChangeRequestReview": "Prüfung läuft",
    "returnerad": "Zurückgeschickt", "återlämnad": "Zurückgeschickt", "sentBack": "Zurückgeschickt",
    "rejected": "Abgelehnt", "nekad": "Abgelehnt", "lost": "Verloren", "processing": "In Bearbeitung",
    "skänktDirekt": "Gespendet", "registrerad": "In Bearbeitung", "tillbakaskickadDirekt": "Zurückgeschickt",
    "tillbakaskickad": "Zurückgeschickt", "borttagen": "Entfernt",
}
SOLD = {"betald", "såld"}
REJECTED_CLAIMS = {"rejected", "denied", "declined", "canceled", "cancelled", "nekad", "avslagen"}
PAY_DEADLINE_DAYS = 14  # Sellpy-App: "Anteil spätestens am ..." = 14 Tage nach Verkauf (aus einem Beispiel abgeleitet)
KIDS_SIZES = set(range(62, 177, 6))
CATEGORIES = [
    ("Bodys & Strampler", ["body", "strampler", "overall", "jumpsuit", "spucktuch", "lätzchen", "tragetuch"]),
    ("Jacken & Mäntel", ["jacke", "mantel", "weste", "parka", "blazer", "sakko", "anorak", "fleece", "anzug", "gilet", "bolero", "poncho", "cape", "bodywarmer", "daunen", "steppjacke"]),
    ("Hemden & Blusen", ["hemd", "bluse"]),
    ("Pullover & Strick", ["pullover", "pulli", "strick", "cardigan", "sweat", "hoodie", "kapuzen"]),
    ("Hosen & Jeans", ["hose", "jeans", "chino", "shorts", "leggings", "jeggings"]),
    ("Shirts & Tops", ["shirt", "top", "polo", "longsleeve", "trainingsoberteil", "trainingsset"]),
    ("Nachtwäsche", ["pyjama", "schlafanzug", "nachthemd"]),
    ("Kleider & Röcke", ["kleid", "rock"]),
    ("Schuhe", ["schuh", "sneaker", "stiefel", "sandale", "boots", "pumps", "slipper", "schnürer", "espadrilles", "ballerina"]),
    ("Accessoires", ["tasche", "gürtel", "mütze", "schal", "krawatte", "armband", "armbänder", "kette", "uhr", "cap",
                     "hut", "kappe", "halswärmer", "multifunktionstuch", "handschuh", "fäustling", "sonnenbrille", "rucksack", "geldbörse", "haarband", "beutel", "helm"]),
    ("Bücher & Spielzeug", ["buch", "actionfigur", "figur", "hilfsmittel", "nicht verkaufbar", "hörspiel", "spiel"]),
    ("Beauty & Duft", ["parfum", "parfüm", "eau de", "creme", "kosmetik", "pflege", "duft"]),
    ("Baby & Kind", ["baby", "kinderwagen", "adapter", "babyschale", "spielzeug", "puzzle", "monitor"]),
    ("Sport & Freizeit", ["sport", "fahrrad", "klimmzug", "hantel", "yoga", "ball", "camping", "training"]),
    ("Haushalt & Technik", ["lampe", "küche", "kabel", "lautsprecher", "kopfhörer", "auto", "werkzeug", "deko", "vase",
                            "radio", "maus", "vorhang", "kissen", "decke", "bürste", "fontäne", "screen"]),
]


def read(name, default):
    p = DATA / name
    return json.loads(p.read_text()) if p.exists() else default


def flat(v):
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    if isinstance(v, dict):
        return ", ".join(f"{x}" for x in v.values())
    return "" if v is None else str(v)


def category(kind):
    s = (kind or "").lower()
    if s.strip() == "set":
        return "Bodys & Strampler"
    for name, words in CATEGORIES:
        if any(w in s for w in words):
            return name
    return "Sonstiges"


def nice_size(raw):
    """'CHILD-CM-86/92' -> '86/92', 'SHOES-EU-23' -> 'EU 23', 'ADULT-INT-L' -> 'L'."""
    if not raw:
        return ""
    parts = raw.split("-")
    if len(parts) >= 3 and parts[0].isupper():
        val = "-".join(parts[2:])
        return f"EU {val}" if parts[0] == "SHOES" else val
    return raw


def is_kids(meta, size):
    demo = flat(meta.get("demography")).lower()
    if demo:
        return any(w in demo for w in ("kinder", "mädchen", "jungen", "baby"))
    if str(size).startswith("CHILD"):
        return True
    text = " ".join(flat(v) for v in meta.values()).lower()
    if re.search(r"\b(kinder|kind|baby|kids|mädchen|jungen)\b", text):
        return True
    nums = [int(x) for x in re.findall(r"\d+", size or "")]
    return bool(nums) and all(n in KIDS_SIZES for n in nums) and ("/" in (size or "") or nums[0] not in (98, 110))


def day(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")) if iso else None


def transform(raw):
    tx_by_item = defaultdict(list)
    for t in raw.get("balance", []):
        if t.get("item"):
            tx_by_item[t["item"]["objectId"]].append(t)
    bag_dates = {b["objectId"]: b.get("createdAt") for b in raw.get("bags", [])}

    items, sales = [], []
    for it in raw.get("items", []):
        meta = it.get("localizedMetadata") or {}
        txs = tx_by_item.get(it["objectId"], [])
        amt = lambda typ: sum(t["delta"]["amount"] for t in txs if t["type"] == typ) / 100  # noqa: E731
        sold_tx = [t for t in txs if t["type"] == "itemSold"]
        status = it.get("itemStatus") or it.get("sellerItemStatus") or ""
        price = (it.get("value") or {}).get("amount", 0) / 100
        brand = flat(meta.get("brand")) or "Ohne Marke"
        kind = flat(meta.get("type")) or "Artikel"
        if meta.get("model"):
            kind = f"{kind}, {flat(meta['model'])}"
        raw_size = flat(meta.get("size") or meta.get("sizeBottom") or meta.get("sizeEstimated") or "")
        size = nice_size(raw_size)
        row = {"id": it["objectId"], "brand": brand, "kind": kind, "size": size, "condition": flat(meta.get("condition")),
               "category": category(flat(meta.get("type"))), "kids": is_kids(meta, raw_size), "demography": flat(meta.get("demography")), "price": price,
               "status": STATUS.get(status, status or "Unbekannt"), "raw": status or "", "bag": (it.get("bag") or {}).get("objectId"),
               "created_at": it.get("createdAt"), "put_at": it.get("putOnShelfAt"), "assorted_at": it.get("assortedAt"),
               "end_at": it.get("updatedAt") if status not in ("utlagd", "registrerad", "processing") else None}
        items.append(row)
        if sold_tx or status in SOLD:
            sold_at = it.get("paidAt") or (sold_tx[0]["createdAt"] if sold_tx else None)
            if not sold_at:  # gerade verkauft, noch nicht gebucht
                sold_at = raw.get("fetched_at")
            start = it.get("putOnShelfAt") or it.get("assortedAt") or it.get("createdAt")
            gross = amt("itemSold") or price
            net = sum(t["delta"]["amount"] for t in txs) / 100 if txs else None
            d0, d1 = day(start), day(sold_at)
            sales.append({**row, "price": gross, "net": net, "commission": -amt("itemCommission"), "ad_fee": -amt("itemAdFee"),
                          "sold_at": sold_at, "days_listed": (d1 - d0).days if d0 and d1 else None,
                          "bag_date": bag_dates.get(row["bag"])})

    sold_ids = {s["id"] for s in sales}
    fee_ids = {t["item"]["objectId"] for t in raw.get("balance", []) if t.get("item")} - sold_ids
    for r in items:  # Ergebnis je Artikel: verkauft / online (offen) / abgelaufen (eingestellt, Gebühr, nicht verkauft)
        r["outcome"] = "sold" if r["id"] in sold_ids else ("online" if r["status"] == "Online" else ("expired" if r["id"] in fee_ids else None))
    unsold_fees = [{"at": t["createdAt"], "amount": t["delta"]["amount"] / 100,
                    "kids": next((i["kids"] for i in items if i["id"] == t["item"]["objectId"]), False),
                    "category": next((i["category"] for i in items if i["id"] == t["item"]["objectId"]), None)}
                   for t in raw.get("balance", []) if t.get("item") and t["item"]["objectId"] not in sold_ids]
    payouts = [{"at": t["createdAt"], "amount": -t["delta"]["amount"] / 100}
               for t in raw.get("balance", []) if t["type"] == "salePayout"]
    other_types = sorted({t["type"] for t in raw.get("balance", [])} - {"itemSold", "itemCommission", "itemAdFee", "salePayout"})
    bag_of = {i["id"]: i["bag"] for i in items}
    unsold_by_bag = defaultdict(float)
    for t in raw.get("balance", []):
        if t.get("item") and t["item"]["objectId"] not in sold_ids:
            unsold_by_bag[bag_of.get(t["item"]["objectId"])] += -t["delta"]["amount"] / 100
    # Sellpy zieht die Anzeigengebühr für Artikel, die noch online sind, schon als "reserviert" ab (App: Verkaufsanteil -> Anzeigengebühren)
    fee_amounts = [round(-t["delta"]["amount"] / 100, 2) for t in raw.get("balance", []) if t["type"] == "itemAdFee"]
    ad_fee_unit = max(set(fee_amounts), key=fee_amounts.count) if fee_amounts else 1.2
    # Seit 2. November 2026 gelten neue Preise (laut Sellpy u. a. 1,30 € Anzeigengebühr): für Hochrechnungen den aktuellen Satz nehmen,
    # und zwar aus den Reservierungen für Artikel, die seit dem Stichtag online sind (sonst aus allen Reservierungen)
    start_of = {i["id"]: (i.get("put_at") or i.get("assorted_at") or i.get("created_at") or "") for i in items}
    recent = [round(-r_["a"] / 100, 2) for r_ in raw.get("reserved") or [] if r_.get("t") == "itemAdFee" and r_.get("a") and start_of.get(r_.get("i"), "") >= "2026-11-02"]
    allres = [round(-r_["a"] / 100, 2) for r_ in raw.get("reserved") or [] if r_.get("t") == "itemAdFee" and r_.get("a")]
    if recent:
        ad_fee_unit = max(set(recent), key=recent.count)
    elif allres:
        ad_fee_unit = max(set(allres), key=allres.count)
    online_ids = {i["id"] for i in items if i["status"] == "Online"}
    res_by_bag, res_n = defaultdict(float), 0
    for r_ in raw.get("reserved") or []:
        if r_.get("t") == "itemAdFee" and not r_.get("settled") and r_.get("i") in online_ids and r_.get("a") is not None:
            res_by_bag[bag_of.get(r_["i"])] += -r_["a"] / 100
            res_n += 1
    have_res = bool(raw.get("reserved"))
    bags = []
    for b in raw.get("bags", []):
        bi = [i for i in items if i["bag"] == b["objectId"]]
        bs = [s for s in sales if s["bag"] == b["objectId"]]
        bags.append({"id": b["objectId"], "created_at": b.get("createdAt"), "items": len(bi), "sold": len(bs),
                     "online": sum(1 for i in bi if i["status"] == "Online"),
                     "gross": sum(s["price"] for s in bs if s["net"] is not None), "net": sum(s["net"] or 0 for s in bs),
                     "pending": sum(1 for s in bs if s["net"] is None), "pending_gross": sum(s["price"] for s in bs if s["net"] is None),
                     "commission": sum(s["commission"] or 0 for s in bs), "ad_fee": sum(s["ad_fee"] or 0 for s in bs),
                     "unsold_fee": unsold_by_bag.get(b["objectId"], 0.0),
                     "reserved_fee": round(res_by_bag.get(b["objectId"], 0.0), 2) if have_res else round(ad_fee_unit * sum(1 for i in bi if i["status"] == "Online"), 2),
                     "reserved_calc": round(ad_fee_unit * sum(1 for i in bi if i["status"] == "Online"), 2),
                     "received_at": min([i["assorted_at"] for i in bi if i.get("assorted_at")] or [None]) if any(i.get("assorted_at") for i in bi) else None,
                     "first_online": min([i["put_at"] for i in bi if i.get("put_at")]) if any(i.get("put_at") for i in bi) else None,
                     "gone": sum(1 for i in bi if i["status"] in ("Gespendet", "Zurückgeschickt", "Entfernt", "Abgelehnt", "Verloren")),
                     "open_prices": [i["price"] for i in bi if i["status"] == "Online"]})
    # Verkauft, aber noch nicht abgerechnet (Status "såld"): Sellpy nennt kein Zahlungsdatum,
    # deshalb Wartezeit aus bereits abgerechneten Artikeln lernen (verkauft gesehen -> Gutschrift)
    track = raw.get("sold_track") or {}
    lags = []
    for it in raw.get("items", []):
        tr = track.get(it["objectId"])
        if tr and it.get("paidAt") and it.get("itemStatus") == "betald":
            d0, d1 = day(tr["sold"]), day(it["paidAt"])
            if d0 and d1 and d1 >= d0:
                lags.append((d1 - d0).days)
    lag_median = sorted(lags)[len(lags) // 2] if len(lags) >= 3 else None
    pending = []
    for it in raw.get("items", []):
        if it.get("itemStatus") != "såld":
            continue
        row = next((i for i in items if i["id"] == it["objectId"]), None)
        if not row:
            continue
        sold = (track.get(it["objectId"]) or {}).get("sold") or it.get("updatedAt")
        d0 = day(sold)
        pay = (d0 + timedelta(days=lag_median)).isoformat() if d0 is not None and lag_median is not None else None
        pending.append({"id": row["id"], "brand": row["brand"], "kind": row["kind"], "size": row["size"], "price": row["price"], "kids": row["kids"], "category": row["category"],
                        "bag": row["bag"], "bag_date": bag_dates.get(row["bag"]), "sold_at": sold, "pay_est": pay,
                        "pay_latest": (d0 + timedelta(days=PAY_DEADLINE_DAYS)).isoformat() if d0 is not None else None})
    purchases, orders = [], []
    # Rücksendungen: Sellpy führt sie als "itemClaims"; abgelehnte zählen nicht
    claim_type = {c["item"]["objectId"]: c.get("type") for c in raw.get("claims", [])
                  if c.get("item") and str(c.get("status", "")).lower() not in REJECTED_CLAIMS}
    for o in raw.get("orders", []):
        pay = {}
        for el in o.get("itemPayments") or []:
            v = el.get("value") or {}
            pay[v.get("itemId")] = (v.get("payment") or {}).get("amount")
        canceled = bool(o.get("dateCanceled")) or o.get("status") in ("canceled", "cancelled")
        total = (o.get("orderPayment") or {}).get("amount") or 0
        li = o.get("lineItems") or []
        cents = lambda x: ((x or {}).get("amount") or 0) / 100  # noqa: E731
        # Sellpy bucht Erstattungen negativ, Rücksendekosten (CLAIM_FREIGHT) positiv
        refunded = -sum(cents(l.get("amountIncludingTax")) for l in li if l.get("type") in ("ITEM_REFUND", "FREIGHT_REFUND"))
        return_fees = sum(cents(l.get("amountIncludingTax")) for l in li if l.get("type") == "CLAIM_FREIGHT")
        disc = lambda t: sum(cents(l.get("discountAmount")) for l in li if l.get("type") == t)  # noqa: E731
        o_items = []
        for it in o.get("items") or []:
            meta = it.get("localizedMetadata") or {}
            raw_size = flat(meta.get("size") or "")
            kind = flat(meta.get("type")) or "Artikel"
            if meta.get("title"):
                kind = f"{kind}: {flat(meta['title'])}"
            ct = claim_type.get(it["objectId"])
            row = {"order": o["objectId"], "item": it["objectId"], "at": o.get("datePaid") or o.get("createdAt"),
                   "brand": flat(meta.get("brand")) or "Ohne Marke", "kind": kind, "size": nice_size(raw_size),
                   "condition": flat(meta.get("condition")), "category": category(flat(meta.get("type"))),
                   "kids": is_kids(meta, raw_size), "price": pay.get(it["objectId"]) or 0,
                   "status": "Storniert" if canceled else ("Behalten" if not ct else ("Reklamiert" if ct == "claim" else "Zurückgeschickt"))}
            o_items.append(row)
            purchases.append(row)
        kept = [r for r in o_items if r["status"] == "Behalten"]
        back = [r for r in o_items if r["status"] in ("Zurückgeschickt", "Reklamiert")]
        orders.append({"id": o["objectId"], "at": o.get("datePaid") or o.get("createdAt"), "total": 0 if canceled else total,
                       "freight": (o.get("freightPayment") or {}).get("amount") or 0, "fast": bool(o.get("isFastHandling")),
                       "save_ship": disc("FREIGHT"), "save_fast": disc("FAST_HANDLING"), "save_item": disc("ITEM"),
                       "claim_fees": return_fees,
                       "credits": ((o.get("creditPaymentCapture") or {}).get("amount") or 0) / 100,
                       "items": len(o_items), "kept": len(kept), "kept_value": sum(r["price"] for r in kept),
                       "returned": len(back), "claimed": sum(1 for r in o_items if r["status"] == "Reklamiert"), "returned_value": sum(r["price"] for r in back),
                       "refunded": refunded if li else sum(r["price"] for r in back), "return_fees": return_fees,
                       "effective": (0 if canceled else total) - (refunded if li else sum(r["price"] for r in back)) + return_fees,
                       "status": "Storniert" if canceled else ("Geliefert" if o.get("dateDelivered") else "Unterwegs"),
                       "kids": bool(o_items) and all(r["kids"] for r in o_items)})
    prow = {p["item"]: p for p in purchases}
    claims = [{"at": c.get("createdAt"), "type": c.get("type"), "status": c.get("status"), "offer": c.get("offer"), "paid": c.get("paidAt"),
               "brand": (prow.get((c.get("item") or {}).get("objectId")) or {}).get("brand"), "kind": (prow.get((c.get("item") or {}).get("objectId")) or {}).get("kind"),
               "price": (prow.get((c.get("item") or {}).get("objectId")) or {}).get("price"), "category": (prow.get((c.get("item") or {}).get("objectId")) or {}).get("category")}
              for c in raw.get("claims", [])]
    # Favoriten: Einträge (auch entfernte) und Details der aktuell aktiven
    bought = {p["item"]: p["status"] for p in purchases if p["status"] != "Storniert"}
    hits = {h["objectId"]: h for h in raw.get("fav_items", [])}
    avail = set(raw.get("fav_available") or [])
    wish_events, favs = [], []
    for w in raw.get("wishlist", []):
        iid = (w.get("item") or {}).get("objectId")
        cur = bool(w.get("selected") and w.get("active"))
        h = hits.get(iid)
        meta = (h or {}).get("metadata") or {}
        raw_size = flat(meta.get("size") or (meta.get("sizes") or ""))
        kids = is_kids(meta, raw_size) if h else None
        wish_events.append({"at": w.get("createdAt"), "cur": cur, "bought": bought.get(iid), "kids": kids,
                            "category": category(flat(meta.get("type"))) if h else None})
        if cur and iid:
            amount = ((h or {}).get("pricing") or {}).get("amount")
            kind = flat(meta.get("type")) or "Artikel"
            if meta.get("model"):
                kind = f"{kind}, {flat(meta['model'])}"
            favs.append({"id": iid, "at": w.get("createdAt"), "known": bool(h), "avail": iid in avail and bool((h or {}).get("for_sale", True)),
                         "brand": flat(meta.get("brand")) or ("Ohne Marke" if h else "Unbekannt"), "kind": kind if h else "nicht mehr gelistet",
                         "size": nice_size(raw_size), "condition": flat(meta.get("condition")), "category": category(flat(meta.get("type"))) if h else "Unbekannt",
                         "demography": flat(meta.get("demography")), "kids": bool(kids), "price": amount, "dropped": bool((h or {}).get("price_drop")),
                         "likes": (h or {}).get("fav_count"), "reserved": bool((h or {}).get("reserved")), "p2p": bool((h or {}).get("p2p")),
                         "listed_at": ((h or {}).get("sale_started") or 0) / 1000 or None, "bought": bought.get(iid)})
    # Abgleich: Buchungen je Verkauf (Tasche) gegen die Taschenrechnung
    led = {}
    for t in raw.get("balance", []):
        sid = (t.get("sale") or {}).get("objectId")
        if sid and t.get("item"):
            led[sid] = led.get(sid, 0) + t["delta"]["amount"] / 100
    checks = []
    for b in bags:
        calc = b["gross"] - b["commission"] - b["ad_fee"] - b["unsold_fee"]
        diff = round(led.get(b["id"], 0) - calc, 2)
        if abs(diff) > 0.01:
            checks.append({"id": b["id"], "created_at": b["created_at"], "diff": diff, "ledger": round(led.get(b["id"], 0), 2), "calc": round(calc, 2)})
    # Eigene Online-Artikel mit Likes (Likes kommen aus der Sellpy-Suche; Preisverlauf aus unseren eigenen Abrufen)
    by_id = {r["id"]: r for r in items}
    ptrack = raw.get("price_track") or {}
    likes = []
    for h in raw.get("own_items") or []:
        n = h.get("fav_count") or 0
        row = by_id.get(h["objectId"])
        if not row or row["status"] != "Online":
            continue
        amt = (h.get("pricing") or {}).get("amount")
        old = ((h.get("price_drop") or {}).get("oldPrice") or {}).get("amount")
        log = ptrack.get(h["objectId"]) or []
        changes = [{"at": b[0], "from": a[1], "to": b[1]} for a, b in zip(log, log[1:])]
        online = h.get("first_offered") or h.get("sale_started")
        restart = h.get("sale_started")
        likes.append({"id": h["objectId"], "brand": row["brand"], "kind": row["kind"], "size": row["size"], "kids": row["kids"],
                      "category": row["category"], "likes": n, "price": amt if amt is not None else row["price"],
                      "start_old": old / 100 if old else None, "reserved": bool(h.get("reserved")), "last_chance": bool(h.get("last_chance")),
                      "online_at": datetime.fromtimestamp(online / 1000, timezone.utc).isoformat() if online else None,
                      "drop_at": datetime.fromtimestamp(restart / 1000, timezone.utc).isoformat() if (restart and old) else None,
                      "changes": changes, "tracked_since": log[0][0] if log else None})
    likes.sort(key=lambda r: (-r["likes"], r["online_at"] or ""))
    credits = [{"at": c["createdAt"], "type": c["type"], "amount": c["delta"]["amount"] / 100} for c in raw.get("credits", [])]
    return {"items": items, "sales": sorted(sales, key=lambda s: s["sold_at"] or ""), "bags": sorted(bags, key=lambda b: b["created_at"] or ""),
            "payouts": payouts, "unsold_fees": unsold_fees, "credits": credits, "credit_now": raw.get("credit_now"), "other_tx_types": other_types, "purchases": sorted(purchases, key=lambda r: r["at"] or ""),
            "orders": sorted(orders, key=lambda r: r["at"] or ""),
            "pending": sorted(pending, key=lambda r: r["sold_at"] or ""), "ad_fee_unit": ad_fee_unit, "gh_token": os.environ.get("DISPATCH_TOKEN", "").strip() or None, "checks": checks, "claims": claims, "reserved_n": res_n, "reserved_total": round(sum(res_by_bag.values()), 2), "reserved_known": have_res, "lag_median": lag_median, "lag_n": len(lags), "likes": likes,
            "wish": sorted(wish_events, key=lambda e: e["at"] or ""), "favs": sorted(favs, key=lambda e: e["at"] or ""),
            "fetched_at": raw.get("fetched_at")}


def main():
    raw = read("sellpy.json", None)
    payload = transform(raw) if raw else transform({})
    payload["built_at"] = datetime.now(timezone.utc).isoformat()
    blob = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = (ROOT / "site" / "template.html").read_text().replace("__DATA__", blob, 1)
    DIST.mkdir(parents=True, exist_ok=True)
    (DIST / "index.html").write_text(html)
    shutil.copytree(ROOT / "site" / "icons", DIST / "icons", dirs_exist_ok=True)
    (DIST / "manifest.webmanifest").write_text(json.dumps({
        "name": "SellDash", "short_name": "SellDash", "start_url": "./", "scope": "./", "display": "standalone",
        "background_color": "#2a78d6", "theme_color": "#2a78d6", "lang": "de",
        "icons": [{"src": "icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]}))
    print(f"ok: dist/index.html gebaut ({len(payload.get('sales', []))} Verkäufe, {len(payload.get('items', []))} Artikel)")


if __name__ == "__main__":
    main()
