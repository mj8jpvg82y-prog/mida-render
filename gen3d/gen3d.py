#!/usr/bin/env python3
"""SofaFit 3D robot: creates GLB models for catalog products from their photos
with free open-source image-to-3D models on Hugging Face (Hunyuan3D / TRELLIS),
compresses them and attaches them to the products in Supabase.

Env: SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, HF_TOKEN (recommended),
     MODE=run|inspect, LIMIT (default 3), PRODUCT_ID (optional),
     MAX_TOTAL_MB (default 800), MAX_FILE_MB (default 8), SPACES (optional, comma list).
Every step is logged to the table public.sf_bot_log so it can be reviewed without GitHub access.
"""
import calendar, io, json, os, shutil, subprocess, sys, tempfile, time, traceback, uuid
import requests
from PIL import Image

URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
HF = os.environ.get("HF_TOKEN") or None
MODE = (os.environ.get("MODE") or "run").strip()
LIMIT = max(1, min(300, int(os.environ.get("LIMIT") or 300)))
RUN_MIN = float(os.environ.get("RUN_MINUTES") or 50)  # time budget per run (GitHub free minutes)
PARALLEL = max(1, min(4, int(os.environ.get("PARALLEL") or 3)))  # products generated at the same time
# Never go past the daily ZeroGPU quota of HF PRO: past it HF bills the account credits.
# The quota window starts at the first GPU use and lasts 24h. Every call's wall time is recorded in sf_gpu_use
# (wall time >= the GPU time HF counts, so the count can only be too high, never too low).
# A product starts only if the time used + a full reservation for every call in flight still stays MARGIN_S under the quota.
QUOTA_S = 60 * float(os.environ.get("HF_DAILY_GPU_MIN") or 40)
MARGIN_S = float(os.environ.get("QUOTA_MARGIN_S") or 30)
RESERVE_S = float(os.environ.get("CALL_RESERVE_S") or (200 if (os.environ.get("MODE") or "").strip() == "upgrade" else 150))  # most one product can take (TRELLIS asks HF for 120s per call)


def quota_window():
    """(seconds used in the current HF window, when it resets as epoch or None)."""
    # Walk the windows from a fixed start. A sliding "last 2 days" start cut the first window in the middle and moved
    # every window after it, so on Dec 22 half of the previous day was counted as today's use.
    rows = []
    while True:
        part = rest("GET", f"sf_gpu_use?at=gte.2026-12-20T00:00:00Z&select=at,seconds&order=at,id&limit=1000&offset={len(rows)}")
        rows += part
        if len(part) < 1000:
            break
    ws, used = None, 0.0
    for r in rows:
        t = calendar.timegm(time.strptime(r["at"][:19], "%Y-%m-%dT%H:%M:%S"))
        if ws is None or t >= ws + 86400:
            ws, used = t, 0.0
        used += float(r["seconds"])
    if ws is None or time.time() >= ws + 86400:
        return 0.0, None
    return used, ws + 86400
T_START = time.time()
PRODUCT_ID = (os.environ.get("PRODUCT_ID") or "").strip()
MAX_TOTAL = float(os.environ.get("MAX_TOTAL_MB") or 900) * 1024 * 1024
MAX_FILE = float(os.environ.get("MAX_FILE_MB") or 8) * 1024 * 1024
RUN = os.environ.get("GITHUB_RUN_ID") or uuid.uuid4().hex[:8]
SPACES = [s.strip() for s in (os.environ.get("SPACES") or "trellis-community/TRELLIS,tencent/Hunyuan3D-2.1,tencent/Hunyuan3D-2").split(",") if s.strip()]
# store order: pilot (Sofa Gallery) first, then Dyego, then Namal; new stores are added after these automatically
ONLY_STORES = {x.strip() for x in (os.environ.get("ONLY_STORES") or "").split(",") if x.strip()}
STORE_ORDER = [x.strip() for x in (os.environ.get("STORE_ORDER") or
    "97987b5f-7c09-40fe-827b-fb8cf51b6568,6ef2933d-9725-4a92-871b-93410e7e4106,8f9a625e-4f49-4954-a4f3-4e3e25dd9b61").split(",") if x.strip()]
SEED_PER_CAT = int(os.environ.get("SEED_PER_CAT") or 2)
FIRST = [x.strip() for x in (os.environ.get("FIRST_PRODUCTS") or
    "f9bebdec-0f89-4267-b8b9-85673713c02b,74f96315-e7cb-46c9-878b-e8dd6471bc37").split(",") if x.strip()]  # Kenzo sofa, Klaus corner
CAT_ORDER = [x.strip() for x in (os.environ.get("CAT_ORDER") or
    "sofa,corner,chair,table,console,dining,dchair,bar,bed,dresser").split(",") if x.strip()]
STORE_ID = (os.environ.get("STORE_ID") or "").strip()
# owner wants only the products he listed (gen3d_priority); set PRIORITY_ONLY=0 to let the robot run the whole catalog
PRIORITY_ONLY = (os.environ.get("PRIORITY_ONLY") or "1").strip() not in ("0", "false", "no")
# build every model from several photos of the product (TRELLIS multi-image), up to MULTI_VIEWS photos
MULTI_VIEWS = max(1, min(6, int(os.environ.get("MULTI_VIEWS") or 4)))
# review mode (default): the new model is saved next to the old one ({pid}-ai-multi.glb) and NOT shown in the app
# until the owner approves it on review.html; REVIEW=0 attaches it to the product right away
FIRST_CATS = {x.strip() for x in (os.environ.get("FIRST_CATS") or "").split(",") if x.strip()}  # these categories first, in every store
FILL = (os.environ.get("FILL_FROM_CATALOG") or "0").strip() in ("1", "true", "yes")  # after the owner list, the rest of the catalog
REVIEW = (os.environ.get("REVIEW") or "1").strip() not in ("0", "false", "no")
# owner's choice (Dec 2): catalog products show the new model right away; a store owner's draft still waits for the owner
AUTO_APPROVE = (os.environ.get("AUTO_APPROVE") or "1").strip() not in ("0", "false", "no")
# new-style keys (sb_secret_...) go only in the apikey header; legacy JWT keys also as Bearer
# quality knobs of TRELLIS (the space's defaults: 12/12 steps, guidance 7.5/3, simplify 0.95, texture 1024).
# MODE=upgrade makes a better model for products that already have one, with the values below, next to the current one.
UPGRADE = MODE == "upgrade"
GEN = {"ss_sampling_steps": int(os.environ.get("SS_STEPS") or (25 if UPGRADE else 12)),
       "slat_sampling_steps": int(os.environ.get("SLAT_STEPS") or (25 if UPGRADE else 12)),
       "ss_guidance_strength": float(os.environ.get("SS_CFG") or 7.5),
       "slat_guidance_strength": float(os.environ.get("SLAT_CFG") or 3.0),
       "mesh_simplify": float(os.environ.get("MESH_SIMPLIFY") or (0.9 if UPGRADE else 0.95)),
       "texture_size": int(os.environ.get("TEXTURE_SIZE") or (2048 if UPGRADE else 1024))}
# compression for phones: max texture side, JPEG quality, and how much of the mesh simplify may remove
TEX_MAX = int(os.environ.get("TEX_MAX") or (2048 if UPGRADE else 1024))
JPEG_Q = int(os.environ.get("JPEG_Q") or (90 if UPGRADE else 84))
SIMP_ERR = os.environ.get("SIMPLIFY_ERROR") or ("0.0004" if UPGRADE else "0.001")
# models copied here too (old and new) so they can be compared after the run (GitHub artifact)
OUT_DIR = os.environ.get("OUT_DIR") or ""
PROVIDER = "trellis-hq" if UPGRADE else ("trellis-multi" if REVIEW else "hunyuan3d")
SEEN = set()
H = {"apikey": KEY, **({"Authorization": f"Bearer {KEY}"} if KEY.startswith("eyJ") else {})}


class InfraError(RuntimeError):
    """All AI services failed for reasons that are not about the product photo."""


def log(msg, level="info", data=None):
    print(f"[{level}] {msg}" + (f" {json.dumps(data, ensure_ascii=False, default=str)[:2000]}" if data is not None else ""), flush=True)
    if not (URL and KEY):
        return
    try:
        requests.post(f"{URL}/rest/v1/sf_bot_log", headers={**H, "Content-Type": "application/json", "Prefer": "return=minimal"},
                      json={"run_id": str(RUN), "level": level, "msg": msg[:2000], "data": data}, timeout=20)
    except Exception:
        pass


def rest(method, path, **kw):
    r = requests.request(method, f"{URL}/rest/v1/{path}", headers={**H, "Content-Type": "application/json", **kw.pop("headers", {})}, timeout=60, **kw)
    if r.status_code >= 300:
        raise RuntimeError(f"{method} {path.split('?')[0]} -> {r.status_code} {r.text[:300]}")
    return r.json() if r.text else None


# ---------- storage budget ----------
def storage_used():
    def ls(prefix):
        out, off = [], 0
        while True:
            r = requests.post(f"{URL}/storage/v1/object/list/sf-models", headers={**H, "Content-Type": "application/json"},
                              json={"prefix": prefix, "limit": 1000, "offset": off}, timeout=60)
            r.raise_for_status()
            j = r.json()
            out += j
            if len(j) < 1000:
                return out
            off += 1000
    total = 0
    for f in ls(""):
        if f.get("id") is None:  # folder
            for g in ls(f["name"] + "/"):
                total += int(((g.get("metadata") or {}).get("size")) or 0)
        else:
            total += int(((f.get("metadata") or {}).get("size")) or 0)
    return total


# ---------- product selection ----------
def pick_products():
    """Phase 1 (seed): in each store, in STORE_ORDER, up to SEED_PER_CAT models per category,
    in the priority order. Phase 2: the rest of every catalog, same store order.
    New stores are picked up automatically after the listed ones."""
    if UPGRADE:
        cols = "id,store_id,name,category,image_url,images,glb_url,gen3d_priority,draft"
        if PRODUCT_ID:
            rows = rest("GET", f"sf_products?id=in.({PRODUCT_ID})&select={cols}")
            order = PRODUCT_ID.split(",")
            if OUT_DIR:  # re-runs (the hourly schedule) skip products whose new model is already saved
                rows = [p for p in rows if not os.path.exists(os.path.join(OUT_DIR, f"{p['id']}-new.glb"))]
            rows.sort(key=lambda p: order.index(p["id"]) if p["id"] in order else 999)
        else:
            # owner's order (Dec 6): sofas, armchairs, coffee tables, then dining, chairs, bar, then beds and dressers.
            # products without a model yet but on the owner's list (a model he rejected) are included too
            cats = [c.strip() for c in (os.environ.get("UPGRADE_CATS") or "sofa,corner,chair,table,dining,dchair,bar,bed,dresser").split(",") if c.strip()]
            rows = rest("GET", f"sf_products?image_url=not.is.null&gen3d_priority=not.is.null&select={cols}&order=gen3d_priority&limit=5000")
            done = {m["product_id"] for m in rest("GET", "sf_models?provider=eq.trellis-hq&status=in.(succeeded,failed)&select=product_id&limit=5000")}
            rows = [p for p in rows if p["id"] not in done and p.get("category") in cats and not p.get("draft")]
            grp = {"sofa": 0, "corner": 0}
            rows.sort(key=lambda p: (grp.get(p["category"], cats.index(p["category"])), p.get("gen3d_priority") or 0))
        if STORE_ID:
            rows = [p for p in rows if p["store_id"] == STORE_ID]
        log("phase: quality upgrade (new model next to the current one)", data={"pending": len(rows), "gen": GEN, "tex_max": TEX_MAX, "jpeg_q": JPEG_Q})
        return rows[:LIMIT]
    if PRODUCT_ID:
        return rest("GET", f"sf_products?id=eq.{PRODUCT_ID}&select=id,store_id,name,category,image_url,images,width_cm,depth_cm,height_cm")
    cols = "id,store_id,name,category,image_url,images,width_cm,depth_cm,height_cm,gen3d_priority,gen3d_requested_at,draft"
    if REVIEW:
        rows = rest("GET", f"sf_products?gen3d_priority=not.is.null&image_url=not.is.null&select={cols}&order=gen3d_priority&limit=5000")
        last = {}
        for m in rest("GET", "sf_models?provider=eq.trellis-multi&status=eq.succeeded&select=product_id,created_at&limit=5000"):
            last[m["product_id"]] = max(last.get(m["product_id"], ""), m["created_at"])
        # done = has a model, made after the store owner's last request (if any)
        done = {pid for pid in last}
        for p in rows:
            if p["id"] in done and p.get("gen3d_requested_at") and last[p["id"]] < p["gen3d_requested_at"]:
                done.discard(p["id"])
        failed = {}
        for m in rest("GET", f"sf_models?provider=eq.trellis-multi&status=eq.failed&select=product_id,created_at&limit=5000"):
            failed.setdefault(m["product_id"], []).append(m["created_at"])
        recent = time.time() - 3 * 86400
        def bad(p):  # failures after the owner's last request only
            f = [x for x in failed.get(p["id"], []) if not p.get("gen3d_requested_at") or x > p["gen3d_requested_at"]]
            return len(f) >= 2 or any(time.mktime(time.strptime(x[:19], "%Y-%m-%dT%H:%M:%S")) > recent for x in f)
        rows = [p for p in rows if p["id"] not in done and not bad(p) and (not STORE_ID or p["store_id"] == STORE_ID)]
        log("phase: owner list, several photos per model, waiting for owner review", data={"priority": len(rows), "views": MULTI_VIEWS})
        if len(rows) < LIMIT and FILL:
            # the owner's list is done: go on with the rest of the catalog (ONLY_STORES, store and category order)
            seen = {p["id"] for p in rows}
            # the server returns 1000 rows at most per request: ask only for the wanted stores, page by page
            only = f"&store_id=in.({','.join(sorted(ONLY_STORES))})" if ONLY_STORES else ""
            more = []
            while True:
                part = rest("GET", f"sf_products?glb_url=is.null&image_url=not.is.null&draft=eq.false{only}&select={cols}&order=id&limit=1000&offset={len(more)}")
                more += part
                if len(part) < 1000:
                    break
            fails = {}
            for m in rest("GET", "sf_models?status=eq.failed&select=product_id,created_at&limit=5000"):
                fails.setdefault(m["product_id"], []).append(m["created_at"])
            def bad2(p):
                f = fails.get(p["id"], [])
                return len(f) >= 2 or any(time.mktime(time.strptime(x[:19], "%Y-%m-%dT%H:%M:%S")) > recent for x in f)
            more = [p for p in more if p["id"] not in seen and p.get("category") in CAT_ORDER and not bad2(p)
                    and (not ONLY_STORES or p["store_id"] in ONLY_STORES) and (not STORE_ID or p["store_id"] == STORE_ID)]
            so = lambda p: STORE_ORDER.index(p["store_id"]) if p["store_id"] in STORE_ORDER else 999
            more.sort(key=lambda p: (p["category"] not in FIRST_CATS, so(p), CAT_ORDER.index(p["category"]), p["name"] or ""))
            log("phase: rest of the catalog", data={"pending": len(more)})
            rows += more
        return rows[:LIMIT]
    rows = rest("GET", f"sf_products?glb_url=is.null&image_url=not.is.null&select={cols}&limit=5000")
    have = rest("GET", "sf_products?glb_url=not.is.null&select=store_id,category&limit=5000")
    tries = rest("GET", "sf_models?provider=in.(hunyuan3d,trellis)&status=eq.failed&select=product_id,created_at&limit=5000")
    bad = {}
    for t in tries:
        bad.setdefault(t["product_id"], []).append(t["created_at"])
    recent = time.time() - 3 * 86400
    def skip(p):
        f = bad.get(p["id"], [])
        return len(f) >= 2 or any(time.mktime(time.strptime(x[:19], "%Y-%m-%dT%H:%M:%S")) > recent for x in f)
    rows = [p for p in rows if p.get("category") in CAT_ORDER and not skip(p)]
    if ONLY_STORES:  # owner's choice: only these stores for now, the rest wait
        rows = [p for p in rows if p["store_id"] in ONLY_STORES]
    if STORE_ID:
        rows = [p for p in rows if p["store_id"] == STORE_ID]
    others = sorted({p["store_id"] for p in rows} - set(STORE_ORDER))
    sorder = STORE_ORDER + others
    def key(p):
        so = sorder.index(p["store_id"]) if p["store_id"] in sorder else 999
        first = FIRST.index(p["id"]) if p["id"] in FIRST else 999
        return (so, first, CAT_ORDER.index(p["category"]), p["name"])
    rows.sort(key=key)
    # owner's priority list (sf_products.gen3d_priority, lower first) always goes before everything else
    prio = sorted([p for p in rows if p.get("gen3d_priority") is not None], key=lambda p: p["gen3d_priority"])
    rows = [p for p in rows if p.get("gen3d_priority") is None]
    if PRIORITY_ONLY:
        log("phase: owner list only", data={"priority": len(prio)})
        return prio[:LIMIT]
    grp = lambda c: "sofa" if c in ("sofa", "corner") else c  # sofas and corner sofas count together
    cnt = {}
    for h in have:
        k = (h["store_id"], grp(h["category"]))
        cnt[k] = cnt.get(k, 0) + 1
    seed = []
    for p in rows:
        k = (p["store_id"], grp(p["category"]))
        if cnt.get(k, 0) < SEED_PER_CAT:
            seed.append(p)
            cnt[k] = cnt.get(k, 0) + 1
    if seed:
        log("phase: 2 per category", data={"priority": len(prio), "pending": len(seed), "first_store": seed[0]["store_id"]})
        return (prio + seed)[:LIMIT]
    log("phase: full catalogs", data={"priority": len(prio), "pending": len(rows)})
    return (prio + rows)[:LIMIT]


# ---------- image prep ----------
CROP_MAP = {}
if os.environ.get("CROP_MAP") and os.path.exists(os.environ["CROP_MAP"]):
    CROP_MAP = json.load(open(os.environ["CROP_MAP"]))  # photo url -> the same photo cut to the main piece (match/crop.mjs)


def prep_image(url, tmp):
    if url in CROP_MAP and os.path.exists(CROP_MAP[url]):
        url = "file://" + os.path.abspath(CROP_MAP[url])
    if url.startswith("file://"):
        im = Image.open(url[7:])
        im = im.convert("RGBA") if im.mode in ("P", "LA", "RGBA") else im.convert("RGB")
        im.thumbnail((1024, 1024))
        p = os.path.join(tmp, f"in{len(os.listdir(tmp))}.png")
        im.save(p)
        return p
    if url.startswith("data:"):
        import base64
        raw = base64.b64decode(url.split(",", 1)[1])
    else:
        r = requests.get(url, timeout=60, headers={"User-Agent": "Mozilla/5.0 SofaFit-3D-robot"})
        r.raise_for_status()
        raw = r.content
    im = Image.open(io.BytesIO(raw))
    im = im.convert("RGBA") if im.mode in ("P", "LA", "RGBA") else im.convert("RGB")
    im.thumbnail((1024, 1024))
    p = os.path.join(tmp, f"in{len(os.listdir(tmp))}.png")
    im.save(p)
    return p


def product_photos(p):
    """The product's photos in the order of the store's site (first = main photo), no duplicates."""
    urls, seen = [], set()
    for u in [p.get("image_url")] + list(p.get("images") or []):
        u = u.get("url") if isinstance(u, dict) else u
        if isinstance(u, str) and u and u not in seen:
            seen.add(u)
            urls.append(u)
    return urls


# ---------- Hugging Face spaces ----------
def find_glb(x):
    if isinstance(x, str):
        return x if x.lower().endswith(".glb") and os.path.exists(x) else None
    if isinstance(x, dict):
        for k in ("value", "path", "name"):
            if k in x:
                g = find_glb(x[k])
                if g:
                    return g
        for v in x.values():
            g = find_glb(v)
            if g:
                return g
    if isinstance(x, (list, tuple)):
        for v in x:
            g = find_glb(v)
            if g:
                return g
    return None


def call(client, api, ep_info, img, handle_file, override=None):
    kw, used_img = {}, False
    for prm in ep_info.get("parameters", []):
        n = prm.get("parameter_name") or prm.get("label")
        comp = (prm.get("component") or "").lower()
        lname = (n or "").lower()
        if override and n in override:
            kw[n] = override[n]
        elif not used_img and comp in ("image", "file") and "mv" not in lname and "multi" not in lname:
            kw[n] = handle_file(img)
            used_img = True
        elif "randomize" in lname:
            kw[n] = False
        elif lname == "seed":
            kw[n] = 0
        elif prm.get("parameter_has_default"):
            kw[n] = prm.get("parameter_default")
        else:
            kw[n] = None
    return client.predict(api_name=api, **kw)


def gallery_paths(out):
    res = []
    for it in out or []:
        x = it
        if isinstance(x, (list, tuple)):
            x = x[0]
        if isinstance(x, dict):
            x = x.get("image", x)
            if isinstance(x, dict):
                x = x.get("path") or x.get("url")
        if isinstance(x, str) and os.path.exists(x):
            res.append(x)
    return res


def gen_with_space(space, img, tmp):
    from gradio_client import Client, handle_file
    imgs = img if isinstance(img, list) else [img]
    img = imgs[0]
    client = Client(space, hf_token=HF, verbose=False)
    api = client.view_api(return_format="dict", print_info=False) or {}
    eps = api.get("named_endpoints", {})
    if space not in SEEN:
        SEEN.add(space)
        log(f"endpoints {space}", "info", {k: [(p.get("parameter_name"), p.get("component"), str(p.get("parameter_default"))[:30]) for p in v.get("parameters", [])] for k, v in eps.items() if not k.startswith("/lambda")})
    if "/generate_and_extract_glb" in eps:  # TRELLIS (new API)
        if "/start_session" in eps:
            try:
                client.predict(api_name="/start_session")
            except Exception:
                pass
        if len(imgs) > 1 and "/preprocess_images" in eps and "/lambda_1" in eps:
            # same as choosing the "Multiple Images" tab in the TRELLIS page: /lambda_1 sets is_multiimage=True for this session
            client.predict(api_name="/lambda_1")
            pre = gallery_paths(client.predict([{"image": handle_file(x), "caption": None} for x in imgs], api_name="/preprocess_images"))
            if len(pre) < 2:
                raise RuntimeError(f"multi-image preprocess returned {len(pre)} images")
            out = call(client, "/generate_and_extract_glb", eps["/generate_and_extract_glb"], pre[0], handle_file,
                       {"multiimages": [{"image": handle_file(x), "caption": None} for x in pre], "multiimage_algo": "stochastic", **GEN})
            return find_glb(out), f"trellis-multi:{len(pre)}"
        if "/lambda" in eps:
            try:
                client.predict(api_name="/lambda")  # "Single Image" tab
            except Exception:
                pass
        pre = img
        if "/preprocess_image" in eps:
            try:
                r = client.predict(handle_file(img), api_name="/preprocess_image")
                if isinstance(r, str) and os.path.exists(r):
                    pre = r
                elif isinstance(r, dict) and os.path.exists(str(r.get("path", ""))):
                    pre = r["path"]
            except Exception as e:
                log("trellis preprocess skipped", "warn", {"err": str(e)[:300]})
        out = call(client, "/generate_and_extract_glb", eps["/generate_and_extract_glb"], pre, handle_file, dict(GEN))
        return find_glb(out), "trellis"
    if "/image_to_3d" in eps and "/extract_glb" in eps:  # TRELLIS (old API)
        if "/start_session" in eps:
            try:
                client.predict(api_name="/start_session")
            except Exception:
                pass
        pre = img
        if "/preprocess_image" in eps:
            pre = client.predict(handle_file(img), api_name="/preprocess_image")
            pre = pre if isinstance(pre, str) else (find_glb(pre) or pre)
        call(client, "/image_to_3d", eps["/image_to_3d"], pre if isinstance(pre, str) else img, handle_file)
        out = call(client, "/extract_glb", eps["/extract_glb"], img, handle_file, {"mesh_simplify": 0.95, "texture_size": 1024})
        return find_glb(out), "trellis"
    for ep in ("/generation_all", "/shape_generation", "/generate", "/predict"):
        if ep in eps:
            out = call(client, ep, eps[ep], img, handle_file)
            g = find_glb(out)
            # generation_all returns (white mesh, textured mesh, ...) -> prefer the last glb (textured)
            if isinstance(out, (list, tuple)):
                gl = [find_glb(o) for o in out]
                gl = [x for x in gl if x]
                if gl:
                    g = gl[-1]
            if g:
                return g, "hunyuan3d"
    raise RuntimeError("no usable endpoint; endpoints=" + ",".join(eps.keys()))


# ---------- compression ----------
GT = shutil.which("gltf-transform")  # installed once by the workflow; npx only as a fallback (parallel npx installs race and fail)


def compress(src, tmp):
    """Smaller model for phones: merge duplicate vertices, simplify the mesh where it doesn't change the shape,
    texture at most 1024px and as JPEG instead of PNG (the texture is most of the file)."""
    cur = src
    steps = [["weld"], ["simplify", "--ratio", "0.5", "--error", SIMP_ERR], ["resize", "--width", str(TEX_MAX), "--height", str(TEX_MAX)],
             ["dedup"], ["prune"]]
    tag = os.path.basename(tmp)
    for i, st in enumerate(steps):
        out = os.path.join(tmp, f"c{i}-{tag}.glb")
        cmd = ([GT] if GT else ["npx", "-y", "@gltf-transform/cli@4"]) + [st[0], cur, out, *st[1:]]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 1000:
            if os.environ.get("COMPRESS_DEBUG"):
                log(f"compress step {st[0]}", data={"kb": round(os.path.getsize(out) / 1024), "out": (r.stdout or "")[-400:]})
            cur = out
        else:
            log(f"compress step {st[0]} skipped", "warn", {"err": (r.stderr or r.stdout)[-500:]})
    try:
        jp = os.path.join(tmp, f"cj-{tag}.glb")
        if glb_jpeg(cur, jp, JPEG_Q) and os.path.getsize(jp) > 1000:
            if os.environ.get("COMPRESS_DEBUG"):
                log("compress step jpeg (python)", data={"kb": round(os.path.getsize(jp) / 1024)})
            cur = jp
    except Exception as e:
        log("compress step jpeg (python) skipped", "warn", {"err": str(e)[:300]})
    return cur


def glb_jpeg(src, dst, quality=84):
    """Re-encode the PNG textures of a GLB as JPEG (opaque textures only). The texture is most of a TRELLIS model,
    so this alone makes the file ~3-5x smaller. Pure Python: rebuilds the binary chunk with every buffer view re-packed."""
    import struct
    b = open(src, "rb").read()
    if b[:4] != b"glTF":
        return False
    pos, js, bin_ = 12, None, None
    while pos < len(b):
        ln, typ = struct.unpack("<II", b[pos:pos + 8]); chunk = b[pos + 8:pos + 8 + ln]; pos += 8 + ln
        if typ == 0x4E4F534A: js = json.loads(chunk)
        elif typ == 0x004E4942: bin_ = chunk
    if js is None or bin_ is None:
        return False
    views = js.get("bufferViews", []); changed = False; data = []
    for v in views:
        o = v.get("byteOffset", 0); data.append(bin_[o:o + v["byteLength"]])
    for im in js.get("images", []):
        if im.get("mimeType") != "image/png" or "bufferView" not in im:
            continue
        pic = Image.open(io.BytesIO(data[im["bufferView"]]))
        if pic.mode in ("RGBA", "LA") and pic.getchannel("A").getextrema()[0] < 250:
            continue  # real transparency: keep PNG
        out = io.BytesIO(); pic.convert("RGB").save(out, "JPEG", quality=quality, optimize=True, progressive=True)
        data[im["bufferView"]] = out.getvalue(); im["mimeType"] = "image/jpeg"; changed = True
    if not changed:
        return False
    nb = bytearray()
    for v, d in zip(views, data):
        while len(nb) % 4: nb.append(0)
        v["byteOffset"] = len(nb); v["byteLength"] = len(d); nb += d
    while len(nb) % 4: nb.append(0)
    js["buffers"] = [{"byteLength": len(nb)}]
    jb = json.dumps(js, separators=(",", ":")).encode()
    while len(jb) % 4: jb += b" "
    total = 12 + 8 + len(jb) + 8 + len(nb)
    with open(dst, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total)); f.write(struct.pack("<II", len(jb), 0x4E4F534A)); f.write(jb)
        f.write(struct.pack("<II", len(nb), 0x004E4942)); f.write(nb)
    return True


def upload(store_id, pid, path):
    obj = f"{store_id}/{pid}{os.environ.get('UPGRADE_SUFFIX') or '-hq'}.glb" if UPGRADE else (f"{store_id}/{pid}-ai-multi.glb" if REVIEW else f"{store_id}/{pid}-ai.glb")
    with open(path, "rb") as f:
        r = requests.post(f"{URL}/storage/v1/object/sf-models/{obj}", headers={**H, "Content-Type": "model/gltf-binary", "x-upsert": "true"}, data=f, timeout=300)
    if r.status_code >= 300:
        raise RuntimeError(f"upload -> {r.status_code} {r.text[:300]}")
    return f"{URL}/storage/v1/object/public/sf-models/{obj}?v={int(time.time())}"


def recompress():
    """Existing models made before the compression worked: download, compress, and replace only if clearly smaller.
    The original is kept in sf-models/backup/ first. No AI quota is used."""
    q = f"sf_products?glb_url=like.*sf-models*&select=id,name,store_id,glb_url&order=name&limit=5000"
    rows = rest("GET", q)
    if STORE_ID:
        rows = [r for r in rows if r["store_id"] == STORE_ID]
    if PRODUCT_ID:
        rows = [r for r in rows if r["id"] in PRODUCT_ID.split(",")]
    rows = rows[:LIMIT]
    log(f"recompress: {len(rows)} models")
    done = saved = 0
    for r in rows:
        url = r["glb_url"].split("?")[0]
        obj = url.split("/object/public/sf-models/")[-1]
        if obj.startswith("backup/"):
            continue
        with tempfile.TemporaryDirectory() as tmp:
            try:
                g = requests.get(url, timeout=120); g.raise_for_status()
                src = os.path.join(tmp, "in.glb"); open(src, "wb").write(g.content)
                out = compress(src, tmp)
                a, b2 = os.path.getsize(src), os.path.getsize(out)
                if out == src or b2 > a * 0.8:
                    log(f"recompress: kept {r['name']}", data={"mb": round(a / 1048576, 2), "new_mb": round(b2 / 1048576, 2)}); continue
                bk = requests.post(f"{URL}/storage/v1/object/sf-models/backup/{obj}", headers={**H, "Content-Type": "model/gltf-binary", "x-upsert": "true"}, data=g.content, timeout=300)
                if bk.status_code >= 300:
                    raise RuntimeError(f"backup -> {bk.status_code} {bk.text[:200]}")
                with open(out, "rb") as f:
                    up = requests.post(f"{URL}/storage/v1/object/sf-models/{obj}", headers={**H, "Content-Type": "model/gltf-binary", "x-upsert": "true"}, data=f, timeout=300)
                if up.status_code >= 300:
                    raise RuntimeError(f"upload -> {up.status_code} {up.text[:200]}")
                rest("PATCH", f"sf_products?id=eq.{r['id']}", json={"glb_url": f"{URL}/storage/v1/object/public/sf-models/{obj}?v={int(time.time())}"})
                done += 1; saved += a - b2
                log(f"recompress: ok {r['name']}", data={"mb": round(a / 1048576, 2), "new_mb": round(b2 / 1048576, 2)})
            except Exception as e:
                log(f"recompress: failed {r['name']}", "warn", {"err": str(e)[:300]})
    log("recompress finished", data={"models": done, "saved_mb": round(saved / 1048576, 1)})


def inspect():
    from gradio_client import Client
    for s in SPACES:
        try:
            c = Client(s, hf_token=HF, verbose=False)
            api = c.view_api(return_format="dict", print_info=False) or {}
            eps = {k: {"params": [(p.get("parameter_name"), p.get("component"), p.get("parameter_has_default"), str(p.get("parameter_default"))[:40]) for p in v.get("parameters", [])],
                       "returns": [r.get("component") for r in v.get("returns", [])]} for k, v in api.get("named_endpoints", {}).items()}
            log(f"inspect {s}: ok", "info", eps)
        except Exception as e:
            log(f"inspect {s}: {type(e).__name__}: {e}"[:1500], "error")


def main():
    if not (URL and KEY):
        print("Missing SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY secrets", file=sys.stderr)
        sys.exit(2)
    log(f"start mode={MODE} limit={LIMIT} hf_token={'yes' if HF else 'no'}", data={"spaces": SPACES, "product": PRODUCT_ID or None})
    if MODE == "inspect":
        inspect()
        return
    if MODE == "recompress":
        recompress()
        return
    used = storage_used()
    log("storage used", data={"mb": round(used / 1048576, 1), "cap_mb": round(MAX_TOTAL / 1048576)})
    gpu_used, resets = quota_window()
    if gpu_used + RESERVE_S > QUOTA_S - MARGIN_S:
        log("daily AI quota is used up, waiting for it to renew", data={"used_min": round(gpu_used / 60, 1), "quota_min": QUOTA_S / 60, "renews_utc": time.strftime("%Y-%m-%d %H:%M", time.gmtime(resets)) if resets else None})
        return
    log("daily AI quota", data={"used_min": round(gpu_used / 60, 1), "quota_min": QUOTA_S / 60})
    prods = pick_products()
    log(f"selected {len(prods)} products", data=[{"id": p["id"], "name": p["name"], "cat": p["category"]} for p in prods])
    # several products at once: most of the time is spent waiting for the AI service, so the same
    # GitHub minutes and the same daily AI quota give about PARALLEL times more models
    import threading
    st = {"done": 0, "streak": 0, "used": used, "stop": None, "gpu": gpu_used, "inflight": 0}
    lock = threading.Lock()
    QUOTA = ("quota", "zerogpu", "exceeded", "429", "too many requests", "rate limit", "gpu task aborted", "no gpu", "out of gpu")
    queue = list(prods)

    def stop(why, level="info"):
        with lock:
            if not st["stop"]:
                st["stop"] = why
                log(why, level)

    def one(p):
        gpu = {"s": 0.0, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        try:
            return one_(p, gpu)
        finally:
            try:
                rest("POST", "sf_gpu_use", json={"at": gpu["at"], "seconds": round(gpu["s"], 1), "product_id": p["id"]})
            except Exception as e:
                log("could not record GPU time", "warn", {"error": str(e)[:300], "seconds": round(gpu["s"], 1)})
            with lock:
                st["gpu"] += gpu["s"]
                st["inflight"] -= 1

    def one_(p, gpu):
        tmp = tempfile.mkdtemp()
        row = rest("POST", "sf_models", headers={"Prefer": "return=representation"}, json={"store_id": p["store_id"], "product_id": p["id"], "provider": PROVIDER, "status": "processing", "progress": 10, "source_images": product_photos(p)[:MULTI_VIEWS]})[0]
        t0 = time.time()
        try:
            img = [prep_image(u, tmp) for u in product_photos(p)[:MULTI_VIEWS]]
            if len(img) < 2:
                img = img[0]
            glb, prov, errs = None, None, []
            for s_ in SPACES:
                try:
                    tc = time.time()
                    try:
                        glb, prov = gen_with_space(s_, img, tmp)
                    finally:
                        gpu["s"] += time.time() - tc
                    if glb:
                        break
                    errs.append(f"{s_}: no glb in output")
                except Exception as e:
                    errs.append(f"{s_}: {type(e).__name__}: {str(e)[:300]}")
            if not glb:
                raise InfraError(" | ".join(errs)[:1500])
            raw = os.path.getsize(glb)
            small = compress(glb, tmp)
            size = os.path.getsize(small)
            if size > MAX_FILE:
                raise RuntimeError(f"model too large after compression: {size/1048576:.1f}MB")
            url = upload(p["store_id"], p["id"], small)
            if UPGRADE:
                if OUT_DIR:
                    os.makedirs(OUT_DIR, exist_ok=True)
                    shutil.copy(small, os.path.join(OUT_DIR, f"{p['id']}-new.glb"))
                    try:
                        g = requests.get(p["glb_url"] or "", timeout=120); g.raise_for_status()
                        open(os.path.join(OUT_DIR, f"{p['id']}-old.glb"), "wb").write(g.content)
                    except Exception as e:
                        log("could not copy the current model for comparison", "warn", {"err": str(e)[:200]})
            elif not REVIEW or (AUTO_APPROVE and not p.get("draft")):
                rest("PATCH", f"sf_products?id=eq.{p['id']}", json={"glb_url": url})
            rest("PATCH", f"sf_models?id=eq.{row['id']}", json={"status": "succeeded", "progress": 100, "glb_url": url, "provider": PROVIDER if (REVIEW or UPGRADE) else prov.split(":")[0], "error": None, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            with lock:
                st["used"] += size
                st["done"] += 1
                st["streak"] = 0
            log(f"ok: {p['name']}", data={"provider": prov, "raw_mb": round(raw / 1048576, 2), "mb": round(size / 1048576, 2), "sec": int(time.time() - t0), "url": url})
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"[:1800]
            with lock:
                st["streak"] += 1
                streak = st["streak"]
            if any(q in msg.lower() for q in QUOTA):
                # quota errors are not the product's fault: do not count them as a failed attempt
                rest("DELETE", f"sf_models?id=eq.{row['id']}")
                log("AI quota reached", "warn", {"error": msg[:600]})
                stop("AI quota reached, stopping until next run", "warn")
                return
            if isinstance(e, InfraError):
                rest("DELETE", f"sf_models?id=eq.{row['id']}")
                log(f"AI services unavailable for: {p['name']}", "warn", {"error": msg[:1500]})
                if streak >= 2 * PARALLEL:
                    stop("AI services unavailable, stopping until next run", "warn")
                return
            rest("PATCH", f"sf_models?id=eq.{row['id']}", json={"status": "failed", "error": msg, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            log(f"failed: {p['name']}", "error", {"error": msg, "trace": traceback.format_exc()[-1200:]})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def worker():
        while True:
            with lock:
                if st["stop"] or not queue:
                    return
            if st["used"] >= MAX_TOTAL:
                stop("storage cap reached, stopping", "warn")
                return
            if time.time() - T_START > RUN_MIN * 60:
                stop("time budget for this run reached, continuing next run")
                return
            if st["streak"] >= 3 * PARALLEL:
                stop("too many failures in a row, stopping until next run", "warn")
                return
            with lock:
                if not queue:
                    return
                # admission: the time used + a full reservation for every call in flight must stay under the quota
                wait = False
                if st["gpu"] + RESERVE_S > QUOTA_S - MARGIN_S:
                    if not st["stop"]:
                        st["stop"] = "quota"
                        log("daily AI quota reached (keeping a margin), stopping until it renews", data={"used_min": round(st["gpu"] / 60, 1), "quota_min": QUOTA_S / 60})
                    return
                if st["gpu"] + (st["inflight"] + 1) * RESERVE_S > QUOTA_S - MARGIN_S:
                    wait = True  # not enough room for another call in parallel: wait for one to finish
                else:
                    st["inflight"] += 1
                    p = queue.pop(0)
            if wait:
                time.sleep(2)
                continue
            one(p)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(PARALLEL)]
    for i, th in enumerate(threads):
        th.start()
        time.sleep(2 * (i < len(threads) - 1))  # stagger the first calls a little
    for th in threads:
        th.join()
    done, used = st["done"], st["used"]
    log(f"finished: {done}/{len(prods)} succeeded", data={"storage_mb": round(used / 1048576, 1)})


if __name__ == "__main__":
    main()
