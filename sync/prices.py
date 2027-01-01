"""Weekly price update (owner's request, Dec 24 and 28): every Sunday at 10:00 Israel time.
Reads the REGULAR public price of every product we show from its store's site. A sale on the site is not taken: a store gives a discount in its own offer.
Also marks what a store has run out of (sold_out), and takes the mark off when it is back.
What it never does: writes a zero or a missing price, touches measures, names, photos or visibility, or changes a price a lot by itself:
a change of more than LIMIT waits for the owner in sf_price_pending.
MODE=dry only reports. Env: MODE, STORE_ID (optional), SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY."""
import datetime as dt, html as H, json, os, re, sys, time
from urllib.parse import unquote, urlsplit
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync as s  # noqa: E402

DRY = (os.environ.get("MODE") or "dry") != "write"
ONLY = (os.environ.get("STORE_ID") or "").strip()
LIMIT = 0.35
# sizes and rules read from the stores' sites on Dec 28 (sync/sizes.json). Applied once, only by hand and only after the owner's approval
# The owner's decision, 2027-01-01: another length does not change the price of a sofa of Sofa Gallery, although its site lists a price for every length.
# The price is the one of the length the sofa is shown in, and the list of lengths stays without prices
ONE_PRICE = {"97987b5f-7c09-40fe-827b-fb8cf51b6568": ("sofa", "corner")}
PLAN = {q["id"]: q for q in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "sizes.json")))} if os.environ.get("APPLY_SIZES") == "yes" else {}
T0, BUDGET = time.time(), 60 * float(os.environ.get("RUN_MINUTES") or 80)
TODAY = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).date()
AMT = r"(?:₪\s*([\d,]{2,10}(?:\.\d{1,2})?)|([\d,]{2,10}(?:\.\d{1,2})?)\s*(?:₪|ש[\"״]ח|NIS|ILS))"


def key(u):
    p = urlsplit(u or "")
    return (p.netloc.lower().removeprefix("www.") + unquote(unquote(p.path)).rstrip("/")).lower()


def num(x):
    try:
        v = round(float(str(x).replace(",", "")), 2)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def regular(*amounts):
    """the price before a sale: the highest of the amounts the site gives for the same thing"""
    return max((x for x in map(num, amounts) if x), default=None)


def shopify_page(t):
    """amounts between the product's title and the cart button: two amounts and a matching -N% = a sale the JSON does not know about"""
    cut = re.search(r"הוספה לעגלה|הוסף לעגלה|הוספה לסל|הוסף לסל|Add to cart|כמות", t)
    seg = t[:cut.start()] if cut else t[:4000]
    a = [num(x[0] or x[1]) for x in re.findall(AMT, seg)]
    pct = [int(x) for x in re.findall(r"[-−–]\s*(\d{1,2})\s*%", seg)]
    for i in range(len(a) - 1):
        lo, hi = sorted((a[i] or 0, a[i + 1] or 0))
        if lo and lo < hi and any(abs((1 - lo / hi) * 100 - p) <= 1 for p in pct):
            return hi, lo
    return None


def text_of(h):
    h = re.sub(r"(?is)<(script|style|noscript|svg)\b.*?</\1>", " ", h)
    return re.sub(r"[ \t\xa0]+", " ", H.unescape(re.sub(r"<[^>]+>", "\n", h)))


def woo_page(h):
    # Tollman's Dot: the price before a discount has a title of its own, and the discounted one comes after it
    m = re.search(r"(?is)מחיר ליחידה\s*:?\s*</div>(.{0,900}?)</bdi>", h)
    if m:
        r = num(next((a or b for a, b in re.findall(AMT, text_of(m[1]).replace("\n", ""))), None))
        if r:
            return r
    m = re.search(r'(?is)<p[^>]*class="[^"]*\bprice\b[^"]*"[^>]*>(.*?)</p>', h)
    if m:
        d, i = re.search(r"(?is)<del\b.*?</del>", m[1]), re.search(r"(?is)<ins\b.*?</ins>", m[1])
        amt = lambda x: next((a or b for a, b in re.findall(AMT, text_of(x).replace("\n", ""))), None)
        r = regular(amt(d[0]), amt(i[0])) if d and i else num(amt(m[1]))
        if r:
            return r
    it = s.html_item("", h) if hasattr(s, "html_item") else None
    return num(it["price"]) if it and it.get("price") else None


def page_sold(h):
    """sold out, only when the page says it in WooCommerce's own line ("המלאי אזל"). None = the page does not say"""
    m = re.search(r'(?is)<p[^>]*class="([^"]*\bstock\b[^"]*)"[^>]*>(.*?)</p>', h)
    return ("out-of-stock" in m[1] or "אזל" in m[2]) if m else None


def get(url, **kw):
    try:
        r = s.http_get(url, **kw)
        return r if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 - one bad page does not stop the store
        return None


def variant_prices(vs):
    """regular price of every variant. When one "compare at" amount is copied to all the variants although their prices differ, it says nothing about a size"""
    P, C = [num(x.get("price")) for x in vs], [num(x.get("compare_at_price")) for x in vs]
    copied = len(vs) > 1 and C[0] and len(set(C)) == 1 and len(set(P)) > 1
    return {x["title"]: p if copied else regular(c, p) for x, p, c in zip(vs, P, C)}


def milano_sizes(h):
    """sizes with a price inside the page of a simple product: <input type=radio name=milano_cat.._choice value="146|7400|">"""
    out = {}
    for m in re.finditer(r"<input[^>]*name=[\"']milano_cat\d+_choice[\"'][^>]*>", h):
        v = re.search(r"value=[\"']([^\"'|]+)\|([\d.]+)", m[0])
        if v and num(v[2]): out[v[1]] = num(v[2])
    return out


def read_shopify(site, rows):
    out, n, seen = {}, 0, set()
    for page in range(1, 60):
        r = get(f"{site}/products.json", params={"limit": 250, "page": page})
        arr = (r.json().get("products") if r else None) or []
        new = [p for p in arr if p["id"] not in seen]
        if not new:
            break
        for p in new:
            seen.add(p["id"]); n += 1
            v = p.get("variants") or []
            if not v:
                continue
            out[key(f"{site}/products/{p['handle']}")] = {"name": p["title"], "p": variant_prices(v)[v[0]["title"]], "own": num(v[0].get("price")),
                "sizes": variant_prices(v), "own_sizes": {x["title"]: num(x.get("price")) for x in v}, "sold": all(x.get("available") is False for x in v)}
        if len(arr) < 250:
            break
        time.sleep(0.4)
    # a discount the store gives by itself at the checkout: the page then crosses out the product's own price, and that is the regular price
    # the customer sees (not the older "compare at" amount, which such a page does not show). A few pages are enough to know which kind of store this is.
    mine = [k for k in (key(r["url"]) for r in rows if r["url"]) if k in out]; own = other = 0
    for k in mine[:: max(1, len(mine) // 12)][:12]:
        r = get("https://" + ("www." if "//www." in site else "") + k); time.sleep(0.6)
        q = shopify_page(text_of(r.text)) if r else None
        if q: own += abs(q[0] - (out[k]["own"] or 0)) < 1.01; other += abs(q[0] - (out[k]["own"] or 0)) >= 1.01
    auto = own >= 3 and own > other
    if auto:
        for v in out.values(): v["p"], v["sizes"] = v["own"], v["own_sizes"]
    return out, {"site_products": n, "auto_discount": auto, "pages_own": own, "pages_other": other}


def read_woo(site, rows):
    out, total, broken, seen = {}, 0, False, set()
    for page in range(1, 200):
        r = get(f"{site}/wp-json/wc/store/v1/products", params={"per_page": 100, "page": page})
        arr = r.json() if r else None
        if not isinstance(arr, list) or not arr:
            broken = page == 1; break
        new = [p for p in arr if p.get("id") not in seen]
        if not new:
            broken = True; break
        for p in new:
            seen.add(p.get("id")); q = p.get("prices") or {}; m = 10 ** int(q.get("currency_minor_unit") or 0)
            f = lambda x: num(int(x) / m) if str(x or "").isdigit() else None
            rng = q.get("price_range") or {}
            pr = regular(f(q.get("regular_price")), f(q.get("price"))) or f(rng.get("min_amount"))
            out[key(p.get("permalink"))] = {"name": s.strip_html(p.get("name")), "p": pr, "sizes": {}, "sold": p.get("is_in_stock") is False}
        if len(arr) < 100:
            break
        time.sleep(0.3)
    info = {"site_products": len(out), "api": not broken}
    # products the list did not give (a cached list, or a site without the API): their own pages
    left = [key(r["url"]) for r in rows if r["url"] and not (out.get(key(r["url"])) or {}).get("p")]
    urls = {key(r["url"]): r["url"] for r in rows if r["url"]}; got = fail = 0
    for k in left:
        if time.time() - T0 > BUDGET or fail >= 15 and not got:
            break
        r = get(urls[k]); q = woo_page(r.text) if r else None; time.sleep(0.6)
        if q:
            got += 1; out[k] = {"name": "", "p": q, "sizes": {}, "sold": page_sold(r.text)}
        elif r and page_sold(r.text):  # a store may hide the price of what it has run out of
            out[k] = {"name": "", "p": None, "sizes": {}, "sold": True}
        else:
            fail += 1
    info.update(pages=len(left), pages_with_price=got)
    # models with a list of sizes: the price of each size is only on the model's own page
    listed = 0
    for r in rows:
        if r["url"] and r.get("sizes") and time.time() - T0 < BUDGET:
            q = get(r["url"]); z = milano_sizes(q.text) if q else {}; time.sleep(0.6)
            if z and key(r["url"]) in out: out[key(r["url"])]["sizes"] = z; listed += 1
    info["pages_with_sizes"] = listed
    return out, info


def size_label(t):
    t = t.split(" / ")[-1] if re.search(r"\d", t.split(" / ")[-1]) else t
    return re.sub(r"\s*/\s*", "×", t).strip() if re.fullmatch(r"\d{2,3}\s*/\s*\d{3}", t.strip()) else t.strip()


def main():
    src = [x for x in s.get_all("sf_store_sources?select=*,sf_stores(name)&enabled=eq.true") if not ONLY or x["store_id"] == ONLY]
    # both weekly starts can pass the hour check when GitHub is late: the second one stops here
    if not DRY and os.environ.get("ONCE") and s.rest("GET", f"sf_price_runs?select=id&stores=not.is.null&at=gte.{TODAY}T00:00:00Z&limit=1"):
        print("already done today"); return
    run = None if DRY else s.rest("POST", "sf_price_runs", headers={"Prefer": "return=representation"}, json={})[0]["id"]
    allst, details = [], []
    for st in src:
        sid, site, name = st["store_id"], st["site_url"].rstrip("/"), (st.get("sf_stores") or {}).get("name")
        R = {"store": name, "changed": 0, "pending": 0, "same": 0, "no_price": 0, "not_found": 0, "no_link": 0}
        try:
            rows = [dict(r, url=r.get("facts_url") or r.get("source_url")) for r in s.get_all(f"sf_products?store_id=eq.{sid}&draft=eq.false&category=neq.kitchen&select=*&order=id")]
            R["products"] = len(rows)
            for r in rows:
                q = PLAN.get(r["id"])
                if not q: continue
                r["_plan"] = {k2: q[k1] for k1, k2 in (("sizes", "sizes"), ("rule", "price_rule"), ("w", "width_cm"), ("d", "depth_cm"), ("h", "height_cm"), ("ch", "chaise_cm"), ("shape", "shape"), ("est", "dims_estimated"), ("hest", "height_estimated")) if q.get(k1) is not None}
                r["_old"] = {k: r.get(k) for k in r["_plan"]}; r.update(r["_plan"])
            seen, info = (read_shopify if st["platform"] == "shopify" else read_woo)(site, rows); R.update(info)
            if len(rows) >= 20 and not seen: raise RuntimeError("the site did not let the robot read it")  # said in the office page, and nothing is changed
            names = {}
            for k, v in seen.items():
                if v["name"]: names.setdefault(s.norm_name(v["name"]), []).append(k)
            plan, flags = [], []
            for r in rows:
                v = seen.get(key(r["url"])) if r["url"] else None
                if not r["url"]:
                    c = names.get(s.norm_name(r["name"])) or []; v = seen[c[0]] if len(c) == 1 else None
                    if not v: R["no_link"] += 1; continue
                if not v: R["not_found"] += 1; continue
                # sold out: the site's own list, or a page that says it in words. The hidden data of a page does not count: "OutOfStock" there also means "sold in the shops only" (Kaza, Tollman's Dot)
                if v.get("sold") is not None:
                    R["sold_out"] = R.get("sold_out", 0) + v["sold"]
                    if "sold_out" in r and bool(r["sold_out"]) != v["sold"]: flags.append((r["id"], v["sold"]))
                if not v["p"]: R["no_price"] += 1; continue
                reg = v["p"]; sizes = r.get("sizes"); ns = None; one = r.get("category") in ONE_PRICE.get(sid, ())
                if sizes and not one and not any(z.get("price") for z in sizes):  # sold by units: no price of its own
                    if not r.get("_plan"): R["same"] += 1; continue
                    R["changed"] += 1; plan.append((r, {"price": None, **r["_plan"]}, "change")); details.append([name, r["id"], r["name"], num(r["price"]), None, "sizes", r["_old"], r["url"]]); continue
                if sizes:  # each size has its own price; the product's price is the price of the size it is shown in
                    by = {size_label(t): q for t, q in v["sizes"].items() if q}; by.update({t: q for t, q in v["sizes"].items() if q}); ns = []
                    for z in sizes:
                        q = by.get(z["v"]) if z.get("v") else by.get(z["label"]) or by.get(z["label"].split(" / ")[-1]); y = {a: b for a, b in z.items() if a != "sale"}
                        if q: y["price"] = round(q)
                        ns.append(y)
                    d = next((y for y in ns if y.get("base")), None) or next((y for y in ns if y.get("w") == r["width_cm"] and (y.get("d") in (None, r["depth_cm"]))), None)
                    if d and num(d.get("price")): reg = d["price"]
                    if one: ns = [{a: b for a, b in y.items() if a != "price"} for y in ns]
                reg = round(reg); old = num(r["price"]); P = {"price": reg}
                if ns is not None and ns != sizes: P["sizes"] = ns
                if r.get("_plan"):
                    P = {**r["_plan"], **P}; R["changed"] += 1; R["sized"] = R.get("sized", 0) + 1
                    plan.append((r, P, "change")); details.append([name, r["id"], r["name"], old, reg, "sizes", r["_old"], r["url"]]); continue
                if old and abs(old - reg) < 1 and "sizes" not in P:
                    R["same"] += 1; plan.append((r, P, "same")); continue
                kind = "pending" if old and abs(reg - old) / old > LIMIT else "change"
                R["pending" if kind == "pending" else "changed"] += 1
                plan.append((r, P, kind)); details.append([name, r["id"], r["name"], old, reg, kind, sizes if "sizes" in P else None, r["url"]])
            got = R["same"] + R["changed"] + R["pending"]
            # a big part of the store "runs out" in one week: more likely that the site changed, so nothing is marked
            if len(rows) >= 20 and sum(x for _, x in flags) > len(rows) * 0.3: flags = []; R["sold_out_skipped"] = True
            # half of the prices jump at once: more likely that the site changed its page than that the store changed its prices
            if got >= 20 and R["pending"] > got * 0.5: R["stopped"] = "too many big changes"
            if not DRY:
                now = dt.datetime.now(dt.timezone.utc).isoformat()
                for i, x in flags:
                    s.rest("PATCH", f"sf_products?id=eq.{i}", headers={"Prefer": "return=minimal"}, json={"sold_out": x})
                for r, P, kind in plan:
                    if kind == "pending" or R.get("stopped"):
                        if kind != "same":
                            s.rest("POST", "sf_price_pending?on_conflict=product_id", headers={"Prefer": "resolution=merge-duplicates,return=minimal"}, json={"product_id": r["id"], "store_id": sid, "old_price": r["price"], "patch": P, "status": "pending", "created_at": now, "decided_at": None})
                    else:
                        s.rest("PATCH", f"sf_products?id=eq.{r['id']}", headers={"Prefer": "return=minimal"}, json={**P, "price_checked_at": now})
        except Exception as e:  # noqa: BLE001 - one store's failure never stops the others
            R["error"] = str(e)[:300]
        s.log(f"prices {name}", "error" if R.get("error") or R.get("stopped") else "info", R); allst.append(R)
    if not DRY:
        s.rest("PATCH", f"sf_price_runs?id=eq.{run}", headers={"Prefer": "return=minimal"}, json={"finished_at": dt.datetime.now(dt.timezone.utc).isoformat(), "stores": allst})
    json.dump({"stores": allst, "details": details}, open("prices.json", "w"), ensure_ascii=False)
    if all(R.get("error") for R in allst): sys.exit(1)


if __name__ == "__main__":
    main()
