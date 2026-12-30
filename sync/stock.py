"""Which of the products we show are out of stock on their store's own site? Reads only the public product lists, writes nothing (a report file).
Env: STORE_ID (optional), SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY."""
import collections, json, os, re, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import prices as P  # noqa: E402
s, key, get = P.s, P.key, P.get


def shopify(site):
    out, seen = {}, set()
    for page in range(1, 60):
        r = get(f"{site}/products.json", params={"limit": 250, "page": page})
        new = [p for p in ((r.json().get("products") if r else None) or []) if p["id"] not in seen]
        if not new: break
        for p in new:
            seen.add(p["id"]); v = [x.get("available") for x in p.get("variants") or []]
            out[key(f"{site}/products/{p['handle']}")] = {"name": p["title"], "in": None if not v or all(x is None for x in v) else any(v), "part": any(v) and not all(v), "back": None}
        time.sleep(0.4)
    return out


def woo(site):
    out, seen = {}, set()
    for page in range(1, 200):
        r = get(f"{site}/wp-json/wc/store/v1/products", params={"per_page": 100, "page": page}); a = r.json() if r else None
        new = [p for p in a if p.get("id") not in seen] if isinstance(a, list) else []
        if not new: break
        for p in new:
            seen.add(p.get("id")); out[key(p.get("permalink"))] = {"name": s.strip_html(p.get("name")), "in": p.get("is_in_stock"), "back": p.get("is_on_backorder"), "buy": p.get("is_purchasable"), "low": p.get("low_stock_remaining"), "text": (p.get("stock_availability") or {}).get("text")}
        if len(a) < 100: break
        time.sleep(0.3)
    return out


def page(u):
    r = get(u); time.sleep(0.5)
    if not r: return None
    m = re.search(r'"availability"\s*:\s*"[^"]*?(InStock|OutOfStock|PreOrder|BackOrder|SoldOut|Discontinued)"', r.text)
    c = re.search(r'<p[^>]*class="[^"]*\bstock\b[^"]*"[^>]*>(.*?)</p>', r.text, re.S)
    b = re.search(r'<(?:body|div)[^>]*class="[^"]*\b(instock|outofstock|onbackorder)\b', r.text)
    return {"name": "", "in": (m[1] not in ("OutOfStock", "SoldOut", "Discontinued")) if m else (b[1] != "outofstock") if b else None, "back": m[1] if m else b[1] if b else None, "text": P.text_of(c[1]).strip()[:60] if c else None}


def main():
    only, rep, det = (os.environ.get("STORE_ID") or "").strip(), [], []
    for st in s.get_all("sf_store_sources?select=*,sf_stores(name)&enabled=eq.true"):
        if only and st["store_id"] != only: continue
        site, name = st["site_url"].rstrip("/"), (st.get("sf_stores") or {}).get("name"); R = collections.Counter()
        try:
            rows = s.get_all(f"sf_products?store_id=eq.{st['store_id']}&draft=eq.false&category=neq.kitchen&select=id,name,facts_url,source_url,category&order=id")
            seen = (shopify if st["platform"] == "shopify" else woo)(site); names = {}
            if not seen and st["store_id"] == only: raise RuntimeError("the list did not open")  # not one page after another when the site does not answer
            for k, v in seen.items(): names.setdefault(s.norm_name(v["name"]), []).append(k)
            for r in rows:
                u = r.get("facts_url") or r.get("source_url"); v = seen.get(key(u)) if u else None
                if not v and not u: c = names.get(s.norm_name(r["name"])) or []; v = seen[c[0]] if len(c) == 1 else None
                if not v and u: v = page(u)
                if not v and not u:  # no link, and the name is not in the list: what does the site's own search give for it?
                    q = get(site + "/", params={"s": r["name"], "post_type": "product"}); time.sleep(0.6)
                    v = {"in": None, "search": [[P.text_of(b).strip()[:80], a] for a, b in re.findall(r'(?is)<a[^>]+href="([^"]+/product/[^"]+)"[^>]*>(.*?)</a>', q.text) if P.text_of(b).strip()][:12], "final": q.url} if q else None
                k = "not found" if not v else "unknown" if v["in"] is None else "out" if not v["in"] else "backorder" if v.get("back") is True or v.get("back") in ("PreOrder", "BackOrder", "onbackorder") else "in"
                R[k] += 1; R["cat " + r["category"] + " " + k] += k == "out"; det.append([name, r["id"], r["name"], r["category"], k, v and {a: b for a, b in v.items() if a != "name"}, u])
            R["texts"] = 0; rep.append({"store": name, "products": len(rows), "site": len(seen), **{k: n for k, n in R.items() if n}})
        except Exception as e:  # noqa: BLE001
            rep.append({"store": name, "error": str(e)[:200]})
        print(json.dumps(rep[-1], ensure_ascii=False), flush=True)
    json.dump({"stores": rep, "details": det}, open("stock.json", "w"), ensure_ascii=False)


if __name__ == "__main__":
    main()
