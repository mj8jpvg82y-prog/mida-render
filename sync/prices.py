"""Weekly price and sale update (owner's request, Dec 24): every Sunday at 10:00 Israel time.
Reads the public price of every product we show from its store's site and updates price / sale price / sale end.
What it never does: writes a zero or a missing price, touches sizes, names, photos or visibility, or changes a price a lot by itself:
a change of more than LIMIT in what the customer pays waits for the owner in sf_price_pending.
MODE=dry only reports. Env: MODE, STORE_ID (optional), SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY."""
import datetime as dt, html as H, json, os, re, sys, time
from urllib.parse import unquote, urlsplit
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync as s  # noqa: E402

DRY = (os.environ.get("MODE") or "dry") != "write"
ONLY = (os.environ.get("STORE_ID") or "").strip()
LIMIT = 0.35
T0, BUDGET = time.time(), 60 * float(os.environ.get("RUN_MINUTES") or 80)
TODAY = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)).date()
MONTHS = {m: i + 1 for i, m in enumerate("ינואר פברואר מרץ אפריל מאי יוני יולי אוגוסט ספטמבר אוקטובר נובמבר דצמבר".split())}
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


def pair(regular, now):
    """(regular, sale or None) from two amounts; a 'sale' that is not lower is not a sale"""
    regular, now = num(regular), num(now)
    if not now and not regular:
        return None
    if not now or not regular:
        return (regular or now, None)
    return (regular, now) if now < regular else (now, None)


def until(text):
    """the last day of a sale, only where the site says it next to the word sale/discount"""
    best = None
    for m in re.finditer(r"(?:מבצע|הנחה|הנחות|סייל|sale)", text, re.I):
        w = text[max(0, m.start() - 60):m.end() + 160]
        d = re.search(r"עד\s+(?:ה[-־]?\s*)?(\d{1,2})\s*[./]\s*(\d{1,2})(?:\s*[./]\s*(\d{2,4}))?", w)
        h = re.search(r"עד\s+(?:ה[-־]?\s*)?(\d{1,2})\s+ב?(" + "|".join(MONTHS) + ")", w)
        try:
            if d:
                y = int(d[3]) + (2000 if len(d[3]) == 2 else 0) if d[3] else TODAY.year
                x = dt.date(y, int(d[2]), int(d[1]))
            elif h:
                x = dt.date(TODAY.year, MONTHS[h[2]], int(h[1]))
            else:
                continue
        except ValueError:
            continue
        if x < TODAY - dt.timedelta(days=60) and not (d and d[3]):
            x = x.replace(year=x.year + 1)
        if TODAY <= x <= TODAY + dt.timedelta(days=120):
            best = max(best or x, x)
    return best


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
    m = re.search(r'(?is)<p[^>]*class="[^"]*\bprice\b[^"]*"[^>]*>(.*?)</p>', h)
    if m:
        d, i = re.search(r"(?is)<del\b.*?</del>", m[1]), re.search(r"(?is)<ins\b.*?</ins>", m[1])
        amt = lambda x: next((a or b for a, b in re.findall(AMT, text_of(x).replace("\n", ""))), None)
        r = pair(amt(d[0]), amt(i[0])) if d and i else pair(amt(m[1]), None)
        if r:
            return r
    it = s.html_item("", h) if hasattr(s, "html_item") else None
    return (it["price"], None) if it and it.get("price") else None


def get(url, **kw):
    try:
        r = s.http_get(url, **kw)
        return r if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 - one bad page does not stop the store
        return None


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
            out[key(f"{site}/products/{p['handle']}")] = {"name": p["title"], "p": pair(v[0].get("compare_at_price"), v[0].get("price")),
                "sizes": {x["title"]: pair(x.get("compare_at_price"), x.get("price")) for x in v}, "until": None}
        if len(arr) < 250:
            break
        time.sleep(0.4)
    # a discount the store gives by itself at the checkout is only on the page: look at a few pages, and read all of them if there is one
    mine = [k for k in (key(r["url"]) for r in rows if r["url"]) if k in out]
    probe, found, pages = mine[:: max(1, len(mine) // 8)][:8], 0, {}
    def look(k):
        r = get("https://" + ("www." if "//www." in site else "") + k)
        if not r:
            return
        t = text_of(r.text); pages[k] = 1; q = shopify_page(t)
        base = out[k]["p"]
        if q and base and abs(q[0] - (base[1] or base[0])) < 1.01 or q and base and abs(q[0] - base[0]) < 1.01:
            f = q[1] / q[0]
            out[k]["p"] = (q[0], q[1]); out[k]["until"] = until(t); out[k]["f"] = f
            return True
    for k in probe:
        found += bool(look(k)); time.sleep(0.6)
    if found:
        for k in mine:
            if k not in pages and time.time() - T0 < BUDGET:
                look(k); time.sleep(0.6)
    return out, {"site_products": n, "page_discount": bool(found), "pages": len(pages)}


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
            pr = pair(f(q.get("regular_price")), f(q.get("sale_price") if p.get("on_sale") else q.get("price"))) or pair(None, f(rng.get("min_amount")))
            out[key(p.get("permalink"))] = {"name": s.strip_html(p.get("name")), "p": pr, "sizes": {}, "until": None}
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
            got += 1; out[k] = {"name": "", "p": q, "sizes": {}, "until": until(text_of(r.text)[:6000]) if q[1] else None}
        else:
            fail += 1
    info.update(pages=len(left), pages_with_price=got)
    return out, info


def size_label(t):
    t = t.split(" / ")[-1] if re.search(r"\d", t.split(" / ")[-1]) else t
    return re.sub(r"\s*/\s*", "×", t).strip() if re.fullmatch(r"\d{2,3}\s*/\s*\d{3}", t.strip()) else t.strip()


def main():
    src = [x for x in s.get_all("sf_store_sources?select=*,sf_stores(name)&enabled=eq.true") if not ONLY or x["store_id"] == ONLY]
    # the regular price goes up when a sale is found, so the app must already know how to show the sale beside it
    if not DRY:
        r = get("https://auro-design.vercel.app/app.html")
        if not r or "function onSale(" not in r.text:
            s.log("prices: stopped, the live app does not show sales yet (merge the prices PR)", "error"); sys.exit(0 if os.environ.get("ONCE") else 1)
    # both weekly starts can pass the hour check when GitHub is late: the second one stops here
    if not DRY and os.environ.get("ONCE") and s.rest("GET", f"sf_price_runs?select=id&stores=not.is.null&at=gte.{TODAY}T00:00:00Z&limit=1"):
        print("already done today"); return
    run = None if DRY else s.rest("POST", "sf_price_runs", headers={"Prefer": "return=representation"}, json={})[0]["id"]
    allst, details = [], []
    for st in src:
        sid, site, name = st["store_id"], st["site_url"].rstrip("/"), (st.get("sf_stores") or {}).get("name")
        R = {"store": name, "changed": 0, "sales": 0, "ended": 0, "pending": 0, "same": 0, "no_price": 0, "not_found": 0, "no_link": 0}
        try:
            rows = [dict(r, url=r.get("facts_url") or r.get("source_url")) for r in s.get_all(f"sf_products?store_id=eq.{sid}&draft=eq.false&category=neq.kitchen&select=*&order=id")]
            R["products"] = len(rows)
            seen, info = (read_shopify if st["platform"] == "shopify" else read_woo)(site, rows); R.update(info)
            names = {}
            for k, v in seen.items():
                if v["name"]: names.setdefault(s.norm_name(v["name"]), []).append(k)
            plan = []
            for r in rows:
                v = seen.get(key(r["url"])) if r["url"] else None
                if not r["url"]:
                    c = names.get(s.norm_name(r["name"])) or []; v = seen[c[0]] if len(c) == 1 else None
                    if not v: R["no_link"] += 1; continue
                if not v: R["not_found"] += 1; continue
                if not v["p"]: R["no_price"] += 1; continue
                reg, sale = v["p"]; sizes = r.get("sizes"); ns = None
                if sizes:  # each size has its own price; the product's price is the price of the size it is shown in
                    f, by = v.get("f"), {size_label(t): q for t, q in v["sizes"].items() if q}; ns = []
                    for z in sizes:
                        q = by.get(z["label"]) or by.get(z["label"].split(" / ")[-1]); y = {a: b for a, b in z.items() if a != "sale"}
                        if q: y["price"] = round(q[0]); sl = round(q[0] * f) if f else round(q[1]) if q[1] else None
                        else: sl = round(z["price"] * f) if f else None
                        if sl: y["sale"] = sl
                        ns.append(y)
                    d = next((y for y in ns if y.get("w") == r["width_cm"] and (y.get("d") in (None, r["depth_cm"]))), None)
                    if d: reg, sale = d["price"], d.get("sale")
                end = v["until"] or (TODAY + dt.timedelta(days=8) if sale else None)
                old_reg, old_sale = num(r["price"]), num(r.get("sale_price"))
                old = old_sale if old_sale and (r.get("sale_until") or "9999") >= str(TODAY) else old_reg
                new = sale or reg
                P = {"price": reg, "sale_price": sale, "sale_until": str(end) if sale else None, "sale_until_known": bool(sale and v["until"])}
                if ns is not None and ns != sizes: P["sizes"] = ns
                if old_reg == reg and old_sale == sale and "sizes" not in P:
                    R["same"] += 1; R["sales"] += bool(sale); plan.append((r, P, "same")); continue
                big = old and abs(new - old) / old > LIMIT
                kind = "pending" if big else "change"
                R["pending" if big else "changed"] += 1; R["sales"] += bool(sale and not big); R["ended"] += bool(old_sale and not sale)
                plan.append((r, P, kind)); details.append([name, r["name"], old_reg, old_sale, reg, sale, P["sale_until"] if P["sale_until_known"] else None, kind])
            got = R["same"] + R["changed"] + R["pending"]
            # half of the prices jump at once: more likely that the site changed its page than that the store changed its prices
            if got >= 20 and R["pending"] > got * 0.5: R["stopped"] = "too many big changes"
            if not DRY:
                now = dt.datetime.now(dt.timezone.utc).isoformat()
                for r, P, kind in plan:
                    if kind == "pending" or R.get("stopped"):
                        if kind != "same":
                            s.rest("POST", "sf_price_pending?on_conflict=product_id", headers={"Prefer": "resolution=merge-duplicates,return=minimal"}, json={"product_id": r["id"], "store_id": sid, "old_price": r["price"], "old_sale": r.get("sale_price"), "patch": P, "status": "pending", "created_at": now, "decided_at": None})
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
