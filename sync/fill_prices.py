"""Fill missing prices of one store's products from its WooCommerce Store API (sites that hide prices on the page).
Only products with no price are changed; nothing else is touched. Env: STORE_ID, SITE."""
import os, sys, time
sys.path.insert(0, os.path.dirname(__file__))
import sync as s

sid, site = os.environ["STORE_ID"], os.environ["SITE"].rstrip("/")
prices, page = {}, 1
while page < 100:
    r = s.http_get(f"{site}/wp-json/wc/store/v1/products", params={"per_page": 100, "page": page})
    if r.status_code != 200:
        break
    arr = r.json()
    if not arr:
        break
    for p in arr:
        it = s.woo_item(p)
        if it["price"]:
            prices[s.norm_url(it["source_url"])] = it["price"]
    page += 1
    time.sleep(0.3)
print(f"prices on the site: {len(prices)}")
rows = s.get_all(f"sf_products?store_id=eq.{sid}&price=is.null&select=id,source_url")
done = 0
for row in rows:
    v = prices.get(s.norm_url(row.get("source_url") or ""))
    if v:
        s.rest("PATCH", f"sf_products?id=eq.{row['id']}", json={"price": v}); done += 1
print(f"products without a price: {len(rows)}, filled: {done}")
