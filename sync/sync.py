#!/usr/bin/env python3
"""SofaFit catalog sync robot.

For every enabled row in public.sf_store_sources it reads the store's website
(WooCommerce Store API, Shopify products.json, or sitemap + product pages),
and adds to public.sf_products every furniture model that we do not have yet.
Models it is not sure about (possible duplicate, unclear category, unclear if it is
furniture, odd dimensions) go to public.sf_sync_pending for the owner to approve.

It NEVER updates or deletes existing products.

Env:
  SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY
  MODE      dry_run (default) | write | apply_approved
  STORE_ID  optional, only this store
  MAX_NEW   max new products per store per run (default and hard cap 200)
  RUN_MINUTES time budget (default 40)
Every step is logged to public.sf_bot_log (run_id, level, msg, data).
"""
import difflib, html, json, os, re, sys, time, traceback, uuid
from urllib.parse import unquote, urlsplit, urlunsplit

try:
    import requests
except ImportError:  # parsing functions are importable without requests (unit tests)
    requests = None

URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
MODE = (os.environ.get("MODE") or "dry_run").strip()
STORE_ID = (os.environ.get("STORE_ID") or "").strip()
HARD_CAP = 200
MAX_NEW = max(1, min(HARD_CAP, int(os.environ.get("MAX_NEW") or HARD_CAP)))
SKIP_NO_DIMS = (os.environ.get("SKIP_NO_DIMS") or "").strip() in ("1", "true")
RUN_MIN = float(os.environ.get("RUN_MINUTES") or 40)
RUN = os.environ.get("GITHUB_RUN_ID") or ("sync-" + uuid.uuid4().hex[:8])
T0 = time.time()
# new-style keys (sb_secret_...) go only in the apikey header; legacy JWT keys also as Bearer
H = {"apikey": KEY, **({"Authorization": f"Bearer {KEY}"} if KEY.startswith("eyJ") else {})}
UA = {"User-Agent": "Mozilla/5.0 (compatible; SofaFit-catalog-sync/1.0)", "Accept": "application/json, text/html;q=0.9, */*;q=0.5"}

CATS = ("sofa", "corner", "chair", "table", "console", "dining", "dchair", "bar", "bed", "dresser")

# typical sizes (cm) used when the website gives none -> dims_estimated = true
TYPICAL = {
    "sofa":    dict(width=240, depth=95, height=85),
    "corner":  dict(width=300, depth=100, height=85, chaise=200),
    "chair":   dict(width=85, depth=85, height=80),
    "table":   dict(width=100, depth=60, height=40),
    "console": dict(width=180, depth=45, height=55),
    "dining":  dict(width=200, depth=100, height=76),
    "dchair":  dict(width=50, depth=55, height=85),
    "bar":     dict(width=45, depth=50, height=100),
    "bed":     dict(width=170, depth=210, height=100),
    "dresser": dict(width=100, depth=45, height=85),
}
# plausible ranges; outside -> the model goes to the approval queue
RANGE = {
    "sofa":    dict(width=(100, 450), depth=(60, 200), height=(50, 120)),
    "corner":  dict(width=(180, 500), depth=(70, 200), height=(50, 120), chaise=(120, 400)),
    "chair":   dict(width=(40, 180), depth=(40, 180), height=(40, 130)),
    "table":   dict(width=(25, 200), depth=(25, 200), height=(20, 80)),
    "console": dict(width=(40, 350), depth=(20, 80), height=(30, 220)),
    "dining":  dict(width=(60, 400), depth=(60, 200), height=(60, 90)),
    "dchair":  dict(width=(35, 80), depth=(35, 80), height=(60, 120)),
    "bar":     dict(width=(30, 70), depth=(30, 70), height=(60, 130)),
    "bed":     dict(width=(80, 260), depth=(180, 260), height=(20, 160)),
    "dresser": dict(width=(30, 250), depth=(25, 70), height=(30, 160)),
}


# ======================================================================
# text helpers
# ======================================================================
QUOTES = "\"'״׳“”„‘’`´"


def strip_html(s):
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s or "")
    s = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>|</h\d>|</tr>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s).replace("\xa0", " ")
    return re.sub(r"[ \t]+", " ", s).strip()


HEB = "א-ת"
_B = rf"(?<![{HEB}a-z])"          # word start (Hebrew/Latin)
_E = rf"(?![{HEB}a-z])"           # word end


def _rx(words, prefix=True):
    """regex for whole Hebrew words, optional one-letter prefix ה/ו/ל/ב."""
    alt = "|".join(sorted(words, key=len, reverse=True))
    pre = "[הולב]?" if prefix else ""
    return re.compile(rf"{_B}{pre}(?:{alt}){_E}", re.I)


RX_BAR = re.compile(rf"{_B}(?:כיסא|כסא|כיסאות|כסאות|כיסאי|כסאי|סטול|סטולים|שרפרף|שרפרפים)\s+(?:ה)?בר{_E}")
RX_KITCHEN = _rx(["מטבח", "מטבחים"])
NONFURN_WORDS = [
    "כרית", "כריות", "כיסוי", "כיסויים", "שטיח", "שטיחים", "מזרן", "מזרנים", "מזרון", "שמיכה", "שמיכות", "מצעים",
    "מנורה", "מנורת", "מנורות", "נברשת", "גוף תאורה", "אהיל", "מראה", "מראת", "מראות", "נר", "נרות", "פמוט", "פמוטים",
    "אגרטל", "אגרטלים", "וזה", "ואזה", "מגש", "מגשים", "קערה", "קערת", "קעריות", "צלחת", "צלחות", "ספל", "כוס", "כוסות",
    "תמונה", "תמונות", "הדפס", "ספר", "מפיץ", "מפיצי", "מגבת", "מגבות", "עציץ", "עציצים", "צמח", "פסל", "פסלון", "שעון",
    "סלסלה", "סל", "מתלה", "קולב", "הדום", "הדומים", "פוף", "פופים", "פוף", "ספסל", "ספסלים", "סטול", "סטולים", "שרפרף",
    "מדף", "מדפים", "כוננית", "ארון", "ארונות", "ויטרינה", "מחשב", "משרדי", "שולחן כתיבה", "בד לריפוד",
    "גיפט", "שובר", "כרטיס",
]
RX_NONFURN = _rx(NONFURN_WORDS)
RX_DRESSER = _rx(["שידה", "שידת", "שידות", "קומודה", "קומודות", "קומודת"])
# owner's rule: a "סלון" model (not "שולחן סלון") is a corner sofa
RX_CORNER = re.compile(rf"{_B}(?:[הו]?פינתי|[הו]?פינתית|[הו]?פינתיות|[הו]?פינתיים)|{_B}(?:ספת|ספה|סלון)\s+L{_E}|^[\s\"'״“”]*סלון{_E}")
RX_DINING = re.compile(rf"{_B}(?:[הו]?פינת\s+אוכל|[הו]?פינות\s+אוכל|[הו]?שולחן\s+(?:ה)?אוכל|[הו]?שולחנות\s+(?:ה)?אוכל|מערכת\s+אוכל)")
RX_DCHAIR = _rx(["כיסא", "כסא", "כיסאות", "כסאות", "כיסאי", "כסאי"])
RX_CHAIR = _rx(["כורסא", "כורסה", "כורסת", "כורסאות", "כורסות", "לאב סיט", "לאבסיט"])
RX_SOFA = re.compile(rf"{_B}(?:[הו]?ספה|[הו]?ספת|[הו]?ספות|דו מושבי|תלת מושבי|דו-מושבי|תלת-מושבי){_E}")
RX_TABLE_LIVING = re.compile(rf"{_B}(?:[הו]?שולחן|[הו]?שולחנות)\s+(?:ה)?(?:סלון|קפה|צד|נוחות){_E}")
RX_TABLE = _rx(["שולחן", "שולחנות", "שולחנון"])
RX_CONSOLE = _rx(["מזנון", "מזנונים", "קונסולה", "קונסולות", "קונסולת", "וויטרינה מזנון"])
RX_BED = _rx(["מיטה", "מיטת", "מיטות"])

# website category names that mean "not furniture for SofaFit"
NONFURN_SITE = ["אקססוריז", "דקורציה", "נרות", "שטיחים", "כריות", "מנורות", "תאורה", "מראות", "תמונות", "ספרי", "אמבט",
                "מגבות", "צמחייה", "כלי מטבח", "מפיצי", "אגרטלים", "ווזות", "וווזות", "מגשי", "פמוטים", "הדומים", "ספסלים",
                "ארונות", "ויטרינות", "מזרנים", "טקסטיל", "אירוח והגשה", "הגשה ואחסון", "כסא מחשב", "מטבחים", "גיפט"]


CAT_RX = [  # (category, regex) in tie-break priority order
    ("bar", RX_BAR), ("kitchen", RX_KITCHEN), ("dresser", RX_DRESSER), ("dining", RX_DINING), ("dchair", RX_DCHAIR),
    ("chair", RX_CHAIR), ("table", RX_TABLE_LIVING), ("sofa", RX_SOFA), ("corner", RX_CORNER), ("console", RX_CONSOLE),
    ("bed", RX_BED), ("table?", RX_TABLE),
]


def classify_text(name):
    """Category from one text (product name or one site category name).
    The head noun decides (Hebrew puts it first): the earliest keyword wins, ties by CAT_RX order.
    Returns a category, 'skip' (clearly not SofaFit furniture), 'table?' (generic table) or None."""
    t = " " + re.sub(r"\s+", " ", (name or "").strip()) + " "
    hits = []
    for i, (cat, rx) in enumerate(CAT_RX):
        m = rx.search(t)
        if m:
            hits.append((m.start(), i, cat))
    if re.search(r"מחשב|משרדי|גיימינג", t):
        return "skip"  # office chairs/desks
    nf = RX_NONFURN.search(t)
    if nf and (not hits or nf.start() < min(h[0] for h in hits)):
        return "skip"
    if not hits:
        return None
    cat = min(hits)[2]
    found = {h[2] for h in hits}
    if cat == "kitchen":
        return "skip"
    if cat == "sofa" and "corner" in found:
        return "corner"
    if cat == "corner" and not ({"sofa"} & found) and re.search(r"פינת\s+אוכל|פינות\s+אוכל", t):
        return "dining"
    return cat


def site_category(cat_name):
    c = (cat_name or "").strip()
    if any(w in c for w in NONFURN_SITE):
        return "skip"
    r = classify_text(c)
    if r == "dresser" and re.search(r"שולחנות|שולחן", c):
        return "table"  # "שולחנות | שידות צד" = side tables
    return "table" if r == "table?" else r


def categorize(name, site_cats=()):
    """-> (category | None, sure: bool, reason)
    category None + sure=True  -> not furniture, skip silently.
    category set  + sure=False -> goes to the approval queue with `reason`."""
    by_name = classify_text(name)
    mapped = [site_category(c) for c in (site_cats or [])]
    site = {m for m in mapped if m and m != "skip"}
    site_skip = any(m == "skip" for m in mapped)
    if by_name == "skip":
        return None, True, "not furniture (name)"
    if by_name == "table?":
        if "dining" in site and "table" not in site:
            return "dining", True, ""
        if site and not (site & {"table", "dining"}):
            return "table", False, f"generic table, site categories {sorted(site)}"
        return "table", True, ""
    if by_name:
        if not site and site_skip:
            return by_name, False, "name looks like furniture but site lists it under accessories"
        groups = [{"sofa", "corner", "chair"}, {"dchair", "bar", "dining"}, {"table", "dining", "dresser", "console"},
                  {"bed", "dresser"}]
        if site and by_name not in site and not any(by_name in g and site & g for g in groups):
            return by_name, False, f"name says {by_name}, site categories say {sorted(site)}"
        return by_name, True, ""
    # nothing in the name
    if site_skip and not site:
        return None, True, "not furniture (site category)"
    if len(site) == 1:
        return next(iter(site)), True, ""
    if site:
        return sorted(site)[0], False, f"category unclear: site categories {sorted(site)}"
    return None, True, "no furniture keyword"


# ----------------------------------------------------------------------
# dimensions
# ----------------------------------------------------------------------
NUM = r"(\d{1,4}(?:[.,]\d{1,2})?)"
UNIT = r"(?:\s*(ס\"מ|ס״מ|ס'מ|סמ|ס”מ|cm|מ\"מ|מ״מ|mm|מטר|מ'|מ׳|מ(?![א-ת])))?"
LABELS = {"אורך": "L", "רוחב": "W", "עומק": "D", "גובה": "H", "קוטר": "R", "שלוחה": "C", "צד קצר": "C",
          "אורך שלוחה": "C", "צד ארוך": "L", "אורך כולל": "L", "רוחב כולל": "W", "גובה כולל": "H", "עומק כולל": "D",
          "עומק ישיבה": "-", "עומק מושב": "-", "גובה מושב": "-", "גובה ישיבה": "-", "גובה משענת": "-",
          "רוחב מושב": "-", "גובה ידית": "-", "גובה ראש": "-", "רוחב ידית": "-", "קוטר רגל": "-",
          "width": "W", "depth": "D", "height": "H", "length": "L", "diameter": "R"}
_LAB = "|".join(sorted((re.escape(k) for k in LABELS), key=len, reverse=True))
FILLER = r"(?:\s*(?:הספה|השולחן|המוצר|הכורסא|המזנון|הכולל|כולל|של|הוא|מ־|מ-|בערך|כ-|כ־|כ|כ\s*-|\(.*?\))\s*)*"
RX_LABELED = re.compile(rf"(?<![א-תa-z])[בלהו]?({_LAB})(?![א-תa-z]){FILLER}\s*[:：\-–=]?\s*(?:כ[-־]?\s*)?{NUM}{UNIT}", re.I)
SEP = r"\s*(?:x|X|×|\*|✕|על|/)\s*"
RX_TRIPLE = re.compile(rf"(?<![\d.]){NUM}{UNIT}{SEP}{NUM}{UNIT}{SEP}{NUM}{UNIT}(?![\d])")
RX_PAIR = re.compile(rf"(?<![\d.]){NUM}{UNIT}{SEP}{NUM}{UNIT}(?![\d.])")
RX_METER = re.compile(rf"(?<![\d.])(\d(?:[.,]\d{{1,2}})?)\s*(?:מטר|מ'|מ׳)(?![א-ת])")
RX_SIDE_R = re.compile(r"ימין|ימני|ימנית|right", re.I)
RX_SIDE_L = re.compile(r"שמאל|שמאלי|שמאלית|left", re.I)


def _cm(v, unit):
    raw = str(v).replace(",", ".")
    v = float(raw)
    u = (unit or "").strip()
    if u in ("מ\"מ", "מ״מ", "mm"):
        v = v / 10
    elif u in ("מטר", "מ'", "מ׳", "מ") or (u == "" and "." in raw and v < 6):
        v = v * 100 if v < 10 else v  # "3.30 מטר" / "אורך: 2.40"
    return round(v)


def parse_dims(text, category=None, name=""):
    """Find width/depth/height (cm) in free Hebrew text. Returns dict with any of
    width, depth, height, chaise, side, shape, src ('labeled'|'triple'|'pair'|'meter'|'name')."""
    out = {}
    for src_text, src in ((text or "", ""), (name or "", "name")):
        if out.get("width") and out.get("depth"):
            break
        t = src_text.replace("‏", "").replace("‎", "")
        lab = {}
        for m in RX_LABELED.finditer(t):
            k = LABELS.get(m.group(1).lower(), LABELS.get(m.group(1)))
            if k and k != "-" and k not in lab:
                v = _cm(m.group(2), m.group(3))
                if 3 <= v <= 600:
                    lab[k] = v
        got = {}
        if lab:
            if "R" in lab:
                got.update(width=lab["R"], depth=lab["R"], shape="round")
            if "R" in lab:
                pass
            elif "L" in lab and "W" in lab and "D" in lab:
                got.update(width=max(lab["L"], lab["W"]), depth=lab["D"], chaise=min(lab["L"], lab["W"]))
            elif "L" in lab or "W" in lab:
                got["width"] = lab.get("L", lab.get("W"))
                if "D" in lab:
                    got["depth"] = lab["D"]
                elif "L" in lab and "W" in lab:
                    got["depth"] = lab["W"]
            elif "D" in lab:
                got["depth"] = lab["D"]
            if "H" in lab:
                got["height"] = lab["H"]
            if "C" in lab:
                got["chaise"] = lab["C"]
            if got:
                got["src"] = src or "labeled"
        if not (got.get("width") and got.get("depth")):
            m = RX_TRIPLE.search(t)
            if m:
                a, b, c = (_cm(m.group(i), m.group(i + 1) or m.group(6)) for i in (1, 3, 5))
                if all(3 <= x <= 600 for x in (a, b, c)):
                    got.setdefault("width", a); got.setdefault("depth", b); got.setdefault("height", c)
                    got["src"] = src or "triple"
            else:
                m = RX_PAIR.search(t)
                if m:
                    a, b = _cm(m.group(1), m.group(2) or m.group(4)), _cm(m.group(3), m.group(4))
                    if all(10 <= x <= 600 for x in (a, b)):
                        got.setdefault("width", a); got.setdefault("depth", b)
                        got["src"] = src or "pair"
        if not got.get("width"):
            m = RX_METER.search(t)
            if m:
                got["width"] = _cm(m.group(1), "מטר"); got["src"] = src or "meter"
        if not got.get("width") and src == "name":
            m = re.search(rf"{_B}קוטר\s*{NUM}", t)
            if m:
                got.update(width=_cm(m.group(1), ""), depth=_cm(m.group(1), ""), shape="round", src="name")
        for k, v in got.items():
            out.setdefault(k, v)
    if category == "corner" and out.get("width"):
        w, d, ch = out.get("width"), out.get("depth"), out.get("chaise")
        if not ch and d and d >= 130:          # "300*170" = long side x chaise, body depth unknown
            out["chaise"], out["depth"] = d, None
        if out.get("chaise") and out["chaise"] > out["width"]:
            out["width"], out["chaise"] = out["chaise"], out["width"]
        out = {k: v for k, v in out.items() if v is not None}
    if category == "corner":
        both = (text or "") + " " + (name or "")
        if RX_SIDE_L.search(both):
            out["side"] = "left"
        elif RX_SIDE_R.search(both):
            out["side"] = "right"
    if out.get("shape") is None and re.search(r"עגול|קוטר", (name or "")):
        out["shape"] = "round"
    if category in ("sofa", "corner", "console", "dining", "dresser") and out.get("width") and out.get("depth") \
            and out["depth"] > out["width"]:
        out["width"], out["depth"] = out["depth"], out["width"]
    return out


def finalize_dims(category, d):
    """Fill missing values with typical ones. -> (dims, estimated, suspicious_reason)"""
    t = TYPICAL[category]
    est = not (d.get("width") and d.get("depth")) or (category == "corner" and not d.get("chaise"))
    res = {"width": d.get("width") or t["width"], "depth": d.get("depth") or t["depth"],
           "height": d.get("height") or t["height"],
           "chaise": (d.get("chaise") or t.get("chaise", 0)) if category == "corner" else 0,
           "side": d.get("side") or "right", "shape": d.get("shape")}
    if res["shape"] == "round" and category not in ("table", "dining"):
        res["shape"] = None
    bad = []
    for k, (lo, hi) in RANGE[category].items():
        v = d.get(k)
        if v is not None and not (lo <= v <= hi):
            bad.append(f"{k}={v} outside {lo}-{hi}")
    return res, est, "; ".join(bad)


# ----------------------------------------------------------------------
# names / duplicates
# ----------------------------------------------------------------------
TYPE_WORDS = {"ספה", "ספת", "ספות", "כורסא", "כורסה", "כורסת", "כורסאות", "סלון", "פינתי", "פינתית", "דגם", "מעצבים",
              "מעוצב", "מעוצבת", "מעוצבים", "כיסא", "כסא", "כיסאות", "כסאות", "בר", "אוכל", "שולחן", "שולחנות", "פינת",
              "מזנון", "קונסולה", "מיטה", "מיטת", "שידה", "שידת", "קומודה", "זוג", "שלישיית", "סט", "לסלון", "the"}
STOP = {"אגוז", "אלון", "טבעי", "נטוראל", "בד", "עור", "דמוי", "ארוג", "בז", "אפור", "שחור", "לבן", "חום", "מוקה",
        "אבן", "סטון", "בראון", "אמבר", "זהב", "כסוף", "ווייט", "בלאק", "וולנאט", "צבע", "עם", "הרחבה", "הרחבות",
        "חלקים", "נפתח", "גדול", "קטן", "ידית", "ימין", "שמאל", "תלת", "דו", "מושבי", "מושב", "נוצות", "רגל", "טופ",
        "קוטר", "כהה", "בהיר", "צד", "קפה", "ללא", "קפיטונז", "מתכת", "זכוכית", "שיש", "טרצו", "בליץ", "סילבר", "gold"}


def norm_name(s):
    s = html.unescape(s or "")
    s = "".join(" " if ch in QUOTES or ch in "()[]{}–—-_,.|:+" else ch for ch in s)
    return re.sub(r"\s+", " ", s).strip().lower()


def model_word(s):
    """The model's own name after "דגם" ("כורסא אלגנטית דגם Jade | Milano" -> "jade"), or ""."""
    m = re.search(r"דגם\s+([^\s|]+)", html.unescape(s or ""))
    return m.group(1).strip().lower() if m else ""


def core_name(s):
    toks = [t for t in norm_name(s).split() if t not in TYPE_WORDS]
    return " ".join(toks)


def sig_tokens(s):
    return {t for t in core_name(s).split() if len(t) >= 3 and t not in STOP and not re.fullmatch(r"[\d.x×]+", t)}


def norm_img(u):
    if not u:
        return ""
    p = urlsplit(u.strip())
    path = unquote(p.path).lower()
    path = re.sub(r"-(?:\d+x\d+|scaled|main(?:-\d+)?)(?=\.\w+$)", "", path)
    return (p.netloc.lower().removeprefix("www.") + path) if p.netloc else path


def norm_url(u):
    if not u:
        return ""
    p = urlsplit(u.strip())
    return urlunsplit((p.scheme or "https", p.netloc.lower().removeprefix("www."), unquote(p.path).rstrip("/"), "", ""))


GROUP = {"sofa": "S", "corner": "S", "chair": "C", "table": "T", "dining": "T", "dchair": "D", "bar": "D",
         "console": "K", "dresser": "K", "bed": "B"}


class Index:
    """What we already have in one store: products + approval-queue rows."""

    def __init__(self, products, pending):
        self.urls = {norm_url(p["source_url"]): p["id"] for p in products if p.get("source_url")}
        self.pending_urls = {norm_url(r["source_url"]): r.get("status") for r in pending}
        self.names = {}
        self.imgs = {}
        self.items = []
        for p in products:
            self.add(p)

    def add(self, p):
        self.names.setdefault(norm_name(p["name"]), p["id"])
        for u in [p.get("image_url")] + list(p.get("images") or []):
            if u and not str(u).startswith("data:"):
                self.imgs.setdefault(norm_img(u), p["id"])
        self.items.append({"id": p["id"], "name": p["name"], "category": p.get("category"),
                           "core": core_name(p["name"]), "sig": sig_tokens(p["name"])})
        if p.get("source_url"):
            self.urls[norm_url(p["source_url"])] = p["id"]

    def check(self, name, category, source_url, images, alt_names=()):
        """-> ('existing', id, why) | ('queued', None, status) | ('doubt', id, why) | ('new', None, '')"""
        u = norm_url(source_url)
        if u in self.urls:
            return "existing", self.urls[u], "source_url"
        if self.pending_urls.get(u, "superseded") != "superseded":  # superseded: look at it again
            return "queued", None, self.pending_urls[u]
        n = norm_name(name)
        if n in self.names:
            return "existing", self.names[n], "same name"
        for im in images or []:
            k = norm_img(im)
            if k and k in self.imgs:
                return "existing", self.imgs[k], "same image"
        core = core_name(name)
        for it in self.items:
            if it["category"] == category and it["core"] and it["core"] == core:
                return "existing", it["id"], "same model name"
        alts = [norm_name(a).replace(" ", "") for a in alt_names if a]
        sig = sig_tokens(name)
        best = None
        mw = model_word(name)
        for it in self.items:
            if GROUP.get(it["category"]) != GROUP.get(category) or not it["core"]:
                continue
            iw = model_word(it["name"])
            if mw and iw and mw != iw:  # "... דגם Emma" vs "... דגם Mia": two models, whatever the other words
                continue
            if it["core"] == core:
                return "doubt", it["id"], f"same model name as '{it['name']}' ({it['category']})"
            ic = it["core"].replace(" ", "")
            if len(ic) >= 3 and any(ic in a for a in alts):
                return "doubt", it["id"], f"web address mentions '{it['name']}'"
            r = difflib.SequenceMatcher(None, core, it["core"]).ratio() if core else 0
            shared = sig & it["sig"]
            if r >= 0.8 or shared:
                score = r + (0.5 if shared else 0)
                if not best or score > best[0]:
                    best = (score, it, shared, r)
        if best:
            _, it, shared, r = best
            why = f"similar to '{it['name']}'" + (f" (shared: {', '.join(sorted(shared))})" if shared else f" ({r:.2f})")
            return "doubt", it["id"], why
        return "new", None, ""


# ======================================================================
# website readers -> list of raw dicts:
#   {source_url, name, site_cats, text, price, images, alt_names, extra_dims}
# ======================================================================
def http_get(url, **kw):
    for i in range(3):
        try:
            r = requests.get(url, headers=UA, timeout=40, **kw)
            if r.status_code in (429, 502, 503, 504):
                time.sleep(5 * (i + 1)); continue
            return r
        except requests.RequestException:
            if i == 2:
                raise
            time.sleep(3 * (i + 1))
    return r


def woo_item(p):
    prices = p.get("prices") or {}
    minor = int(prices.get("currency_minor_unit") or 0)
    raw = prices.get("price") or (prices.get("price_range") or {}).get("min_amount")
    try:
        price = round(int(raw) / (10 ** minor), 2) if raw not in (None, "") else None
    except ValueError:
        price = None
    attrs = " | ".join(f"{a.get('name')}: {', '.join(t.get('name', '') for t in a.get('terms') or [])}"
                       for a in p.get("attributes") or [])
    text = " \n ".join(x for x in (strip_html(p.get("short_description")), strip_html(p.get("description")), attrs) if x)
    return {"source_url": p.get("permalink"), "name": strip_html(p.get("name")),
            "site_cats": [html.unescape(c.get("name", "")) for c in p.get("categories") or []],
            "text": text, "price": price or None,
            "images": [i.get("src") for i in p.get("images") or [] if i.get("src")],
            "alt_names": [], "ext_id": p.get("id")}


def read_woocommerce(site, opts, log):
    api = f"{site}/wp-json/wc/store/v1/products"
    out, seen, broken, total = [], set(), False, 0
    for page in range(1, 301):
        r = http_get(api, params={"per_page": 100, "page": page})
        if r.status_code == 400 and page > 1:
            break  # past the last page
        if r.status_code != 200:
            log(f"store api page {page} -> {r.status_code}", "warn")
            broken = True
            break
        arr = r.json()
        if not isinstance(arr, list) or not arr:
            break
        new = [p for p in arr if p.get("id") not in seen]
        if not new:  # the same page again: the site (or its cache) ignores ?page=
            broken = True
            break
        for p in new:
            seen.add(p.get("id")); out.append(woo_item(p))
        total = int(r.headers.get("X-WP-Total") or 0) or total
        if total and len(out) >= total:
            break
        time.sleep(0.3)
    if total and len(out) < total:
        broken = True
    log("store api", data={"got": len(out), "total_header": total or None, "paging_ok": not broken})
    if broken:
        log("store api list does not page, reading the product sitemap too", "warn")
        out += read_sitemap(site, opts, log, known={norm_url(x["source_url"]) for x in out}, woo_api=api)
    return out


SITEMAPS = ["/product-sitemap.xml", "/wp-sitemap-posts-product-1.xml", "/sitemap_index.xml", "/sitemap.xml"]


def sitemap_urls(site, log, path_rx=None):
    """path_rx (sf_store_sources.options.product_path): product pages that are not under /product(s)/, e.g. /catalog-products/"""
    prx = re.compile(path_rx) if path_rx else re.compile(r"/(product|products)/")
    found = []
    todo = [site + s for s in SITEMAPS]
    done = set()
    while todo and len(done) < 30:
        u = todo.pop(0)
        if u in done:
            continue
        done.add(u)
        try:
            r = http_get(u)
        except Exception:
            continue
        if r.status_code != 200 or "<" not in r.text[:200]:
            continue
        locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text)
        if "<sitemapindex" in r.text:
            todo += [l for l in locs if re.search(r"product", l, re.I)]
            continue
        mods = re.findall(r"<url>\s*<loc>\s*([^<\s]+)\s*</loc>\s*(?:<lastmod>([^<]+)</lastmod>)?", r.text)
        found += [(l, m) for l, m in mods if prx.search(l)]
        if found and "product" in u:
            nxt = re.sub(r"(\d*)\.xml$", lambda m: f"{int(m.group(1) or 1) + 1}.xml", u)
            if nxt != u and nxt not in done:
                todo.insert(0, nxt)
    uniq = {}
    for l, m in found:
        uniq.setdefault(l, m)
    return list(uniq.items())


def read_sitemap(site, opts, log, known=(), woo_api=None):
    since = (opts or {}).get("sitemap_since") or ""
    urls = sitemap_urls(site, log, (opts or {}).get("product_path"))
    log("sitemap", data={"product_urls": len(urls), "since": since or None})
    out = []
    for loc, lastmod in urls:
        if time.time() - T0 > RUN_MIN * 60:
            log("time budget reached while reading pages", "warn"); out.append({"_partial": True}); break
        if norm_url(loc) in known or (since and lastmod and lastmod[:19] < since[:19]):
            continue
        slug = unquote(urlsplit(loc).path.rstrip("/").rsplit("/", 1)[-1]).replace("-", " ")
        if classify_text(slug) == "skip":
            continue
        try:
            r = http_get(loc)
            if r.status_code != 200:
                continue
            page = r.text
            item = None
            m = re.search(r"add-to-cart=(\d+)|postid-(\d+)|data-product_id=\"(\d+)\"", page)
            if woo_api and m:
                pid = next(g for g in m.groups() if g)
                j = http_get(f"{woo_api}/{pid}")
                if j.status_code == 200:
                    item = woo_item(j.json())
                    item["source_url"] = item["source_url"] or loc
            if not item:
                item = html_item(loc, page)
            if item:
                out.append(item)
        except Exception as e:
            log(f"page failed {loc}: {e}", "warn")
        time.sleep(0.4)
    return out


def html_item(loc, page):
    def meta(p):
        m = re.search(rf'<meta[^>]+(?:property|name)=["\']{re.escape(p)}["\'][^>]+content=["\']([^"\']*)', page, re.I) or \
            re.search(rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+(?:property|name)=["\']{re.escape(p)}["\']', page, re.I)
        return html.unescape(m.group(1)).strip() if m else ""
    name, price, imgs, desc = meta("og:title"), meta("product:price:amount"), [], meta("og:description")
    for blob in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            j = json.loads(blob)
        except Exception:
            continue
        nodes = j.get("@graph", [j]) if isinstance(j, dict) else j
        for n in nodes if isinstance(nodes, list) else []:
            if isinstance(n, dict) and "Product" in str(n.get("@type")):
                name = n.get("name") or name
                desc = strip_html(n.get("description") or "") or desc
                im = n.get("image")
                imgs += [x if isinstance(x, str) else x.get("url", "") for x in (im if isinstance(im, list) else [im]) if x]
                off = n.get("offers")
                off = off[0] if isinstance(off, list) and off else off
                if isinstance(off, dict):
                    price = off.get("price") or off.get("lowPrice") or price
    if not imgs and meta("og:image"):
        imgs = [meta("og:image")]
    short = re.search(r'class="[^"]*short-description[^"]*"[^>]*>(.*?)</div>', page, re.S)
    cats = [strip_html(c) for c in re.findall(r'rel="tag"[^>]*>(.*?)</a>', re.search(r'class="posted_in"(.*?)</span>', page, re.S).group(1))] \
        if re.search(r'class="posted_in"', page) else []
    if not name:
        return None
    # sizes often sit in the product attributes block ("מידות" heading + "140X50X36H ס"מ"), not in the description
    body = strip_html(re.sub(r'<(script|style)[^>]*>.*?</\1>', ' ', page, flags=re.S | re.I))
    dim_bits = [body[m.start():m.start() + 90] for m in re.finditer(r'מידות|Dimensions|גודל', body)][:4]
    # some sites show each size under its own heading ("אורך" / "250 ס״מ" / "עומק" / "130 ס״מ")
    dim_bits += [body[m.start():m.start() + 40] for m in re.finditer(r'(?<![א-ת])(?:אורך|רוחב|עומק|גובה|קוטר)(?![א-ת])\s*[:\-–]?\s*\d', body)][:8]
    try:
        price = float(str(price).replace(",", "")) if price else None
    except ValueError:
        price = None
    name = re.sub(r"\s*\|\s*[^|]{2,30}$", "", strip_html(name)) if "|" in name else name  # "דגם Emma | Milano": drop the site name
    return {"source_url": loc, "name": strip_html(name), "site_cats": cats,
            "text": " \n ".join(x for x in (strip_html(short.group(1)) if short else "", desc, *dim_bits) if x),
            "price": price or None, "images": imgs, "alt_names": []}


def decode_handle(h):
    """Shopify handles are either readable ('מיטה-דגם-נוי') or UTF-8 bytes in hex ('d7-a1-d7-a4-...')."""
    h = unquote(h or "")
    parts = h.split("-")
    if parts and sum(bool(re.fullmatch(r"[0-9a-f]{2}", x)) for x in parts) >= max(4, len(parts) * 0.7):
        bs, words = bytearray(), []
        for x in parts:
            if re.fullmatch(r"[0-9a-f]{2}", x):
                bs.append(int(x, 16))
            else:
                words.append(bs.decode("utf-8", "ignore")); bs = bytearray(); words.append(x)
        words.append(bs.decode("utf-8", "ignore"))
        return " ".join(w for w in words if w)
    return h.replace("-", " ")


def shopify_item(site, p):
    variants = p.get("variants") or []
    prices = []
    for v in variants:
        try:
            x = float(v.get("price") or 0)
            if x > 0:
                prices.append(x)
        except ValueError:
            pass
    sizes = [v.get("title") or "" for v in variants]
    extra = {}
    sz = [re.match(r"\s*(\d{2,3})\s*[/x×*]\s*(\d{3})\s*$", s) for s in sizes]
    sz = [m for m in sz if m]
    if sz:
        pick = next((m for m in sz if m.group(1) == "160"), sz[0])
        extra = {"width": int(pick.group(1)), "depth": int(pick.group(2)), "mattress": True}
    handle = p.get("handle") or ""
    tags = p.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",")]
    return {"source_url": f"{site}/products/{handle}", "name": strip_html(p.get("title")),
            "site_cats": [t for t in tags + [p.get("product_type") or ""] if t and t.lower() != "ai images"],
            "text": strip_html(p.get("body_html")), "price": min(prices) if prices else None,
            "images": [i.get("src") for i in p.get("images") or [] if i.get("src")],
            "alt_names": [decode_handle(handle)],
            "extra_dims": extra}


def read_shopify(site, opts, log):
    out, seen = [], set()
    for page in range(1, 60):
        r = http_get(f"{site}/products.json", params={"limit": 250, "page": page})
        if r.status_code != 200:
            log(f"products.json page {page} -> {r.status_code}", "warn")
            break
        arr = (r.json() or {}).get("products") or []
        new = [p for p in arr if p.get("id") not in seen]
        if not new:
            break
        for p in new:
            seen.add(p.get("id")); out.append(shopify_item(site, p))
        if len(arr) < 250:
            break
        time.sleep(0.5)
    return out


READERS = {"woocommerce": read_woocommerce, "shopify": read_shopify, "sitemap": read_sitemap}


# ======================================================================
# decide what to do with one site product
# ======================================================================
# Owner's order: the main pieces first (living + dining), then bedrooms. Never kids, garden or office furniture.
ONLY_CATS = {c.strip() for c in (os.environ.get("ONLY_CATS") or "").split(",") if c.strip()}
NOT_HOME_RX = re.compile(r"ילד|ילדים|תינוק|נוער|גן\b|גינה|גינת|חוץ|מרפסת|שיזוף|בריכה|משרד|ארגונומ|גיימינג|"
                         r"kid|child|junior|baby|garden|outdoor|patio|balcony|pool|sunbed|lounger|office|desk chair|gaming", re.I)


def not_home(it):
    blob = " ".join([it.get("name") or "", " ".join(it.get("site_cats") or []), unquote(it.get("source_url") or "")])
    return bool(NOT_HOME_RX.search(blob))


def plan_item(it, idx):
    """-> dict(action=skip|existing|queued|add|pending, ...)"""
    name = it["name"]
    if not_home(it):
        return {"action": "skip", "why": "kids / garden / office"}
    cat, sure, why = categorize(name, it.get("site_cats"))
    if cat is None:
        return {"action": "skip", "why": why}
    if ONLY_CATS and cat not in ONLY_CATS:
        return {"action": "skip", "why": f"{cat} not in this round"}
    d = parse_dims(it.get("text", ""), cat, name)
    if cat == "table" and (d.get("height") or 0) >= 65 and (d.get("width") or 0) >= 70:
        cat = "dining"  # a plain "שולחן" at dining height
        d = parse_dims(it.get("text", ""), cat, name)
    ex = it.get("extra_dims") or {}
    if ex and not (d.get("width") and d.get("depth")):
        d = {**{k: v for k, v in ex.items() if k in ("width", "depth")}, **{k: v for k, v in d.items() if v}}
    dims, est, bad = finalize_dims(cat, d)
    if ex.get("mattress"):
        est = True  # mattress size, the frame is a bit larger
    state, match, mwhy = idx.check(name, cat, it["source_url"], it.get("images"), it.get("alt_names") or ())
    if state in ("existing", "queued"):
        return {"action": state, "why": mwhy, "match": match}
    reasons = []
    if not sure:
        reasons.append(why)
    if state == "doubt":
        reasons.append("possible duplicate: " + mwhy)
    if bad:
        reasons.append("dims look wrong: " + bad)
    imgs = [u for u in (it.get("images") or []) if u][:4]
    rec = {"name": name[:200], "category": cat, "dims": dims, "estimated": est, "price": it.get("price"),
           "images": imgs, "source_url": it["source_url"], "dims_src": d.get("src")}
    if not imgs:
        reasons.append("no image")
    if reasons:
        return {"action": "pending", "rec": rec, "why": "; ".join(reasons), "match": match}
    return {"action": "add", "rec": rec}


def product_row(store_id, rec):
    d = rec["dims"]
    row = {"store_id": store_id, "name": rec["name"], "category": rec["category"],
           "width_cm": d["width"], "depth_cm": d["depth"], "height_cm": d["height"],
           "chaise_cm": d.get("chaise") or 0, "side": d.get("side") or "right",
           "dims_estimated": bool(rec["estimated"]), "price": rec.get("price"),
           "image_url": (rec["images"] or [None])[0], "images": rec["images"],
           "source_url": rec["source_url"]}
    if d.get("shape") in ("rect", "round"):
        row["shape"] = d["shape"]
    return row


# ======================================================================
# Supabase
# ======================================================================
def log(msg, level="info", data=None):
    print(f"[{level}] {msg}" + (f" {json.dumps(data, ensure_ascii=False, default=str)[:3000]}" if data is not None else ""), flush=True)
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


def get_all(path):
    out, off = [], 0
    while True:
        part = rest("GET", f"{path}&limit=1000&offset={off}")
        out += part
        if len(part) < 1000:
            return out
        off += 1000


def sync_store(src):
    sid, site, platform = src["store_id"], src["site_url"].rstrip("/"), src["platform"]
    opts = src.get("options") or {}
    cap = max(1, min(HARD_CAP, int(opts.get("max_new") or MAX_NEW), MAX_NEW))
    write = MODE == "write"
    log(f"store start {site}", data={"store_id": sid, "platform": platform, "mode": MODE, "cap": cap})
    products = get_all(f"sf_products?store_id=eq.{sid}&select=id,name,category,image_url,images,source_url")
    pending = get_all(f"sf_sync_pending?store_id=eq.{sid}&select=source_url,status")
    idx = Index(products, pending)
    items = READERS[platform](site, opts, lambda m, l="info", data=None: log(m, l, data))
    partial = any(i.get("_partial") for i in items)
    items = [i for i in items if not i.get("_partial") and i.get("name") and i.get("source_url")]
    st = {"found": len(items), "not_furniture": 0, "existing": 0, "already_queued": 0, "added": 0, "queued": 0,
          "no_dims": 0, "errors": 0, "capped": 0}
    ex_add, ex_pend, ex_nodims, ex_exist, errs = [], [], [], [], []
    seen_urls = set()
    for it in items:
        u = norm_url(it["source_url"])
        if u in seen_urls:
            continue
        seen_urls.add(u)
        try:
            p = plan_item(it, idx)
        except Exception as e:
            st["errors"] += 1; errs.append(f"{it['name']}: {e}"); continue
        a = p["action"]
        if a == "skip":
            st["not_furniture"] += 1; continue
        if a == "existing":
            st["existing"] += 1
            if len(ex_exist) < 8:
                ex_exist.append(f"{it['name']} ~ {p['why']}")
            continue
        if a == "queued":
            st["already_queued"] += 1; continue
        rec = p["rec"]
        if a == "add":
            if SKIP_NO_DIMS and rec["estimated"]:
                st["skipped_no_dims"] = st.get("skipped_no_dims", 0) + 1; continue  # owner's rule: only models with real sizes on the site
            if st["added"] >= cap:
                st["capped"] += 1; continue
            row = product_row(sid, rec)
            try:
                if write:
                    res = rest("POST", "sf_products", json=row, headers={"Prefer": "return=representation"})
                    row["id"] = res[0]["id"]
                else:
                    row["id"] = "dry-" + uuid.uuid4().hex[:6]
                idx.add({**row, "name": rec["name"]})
                st["added"] += 1
                if rec["estimated"]:
                    st["no_dims"] += 1
                    if len(ex_nodims) < 15:
                        ex_nodims.append(rec["name"])
                if len(ex_add) < 15:
                    ex_add.append({"name": rec["name"], "cat": rec["category"],
                                   "dims": f"{row['width_cm']}x{row['depth_cm']}x{row['height_cm']}" + (f" ch{row['chaise_cm']}" if row["chaise_cm"] else ""),
                                   "est": rec["estimated"], "price": rec["price"], "url": rec["source_url"]})
            except Exception as e:
                st["errors"] += 1; errs.append(f"{rec['name']}: {e}")
        elif a == "pending":
            if st["queued"] >= cap:
                st["capped"] += 1; continue
            prow = {"store_id": sid, "source_url": rec["source_url"], "name": rec["name"],
                    "category_guess": rec["category"],
                    "dims": {**rec["dims"], "estimated": rec["estimated"], "src": rec.get("dims_src")},
                    "price": rec["price"], "images": rec["images"], "reason": p["why"][:1000],
                    "possible_match_product_id": p.get("match") if p.get("match") and not str(p.get("match")).startswith("dry-") else None}
            try:
                if write:
                    rest("POST", "sf_sync_pending?on_conflict=store_id,source_url", json=prow,
                         headers={"Prefer": "resolution=ignore-duplicates,return=minimal"})
                idx.pending_urls[norm_url(rec["source_url"])] = "pending"
                st["queued"] += 1
                if len(ex_pend) < 15:
                    ex_pend.append({"name": rec["name"], "cat": rec["category"], "why": p["why"]})
            except Exception as e:
                st["errors"] += 1; errs.append(f"{rec['name']}: {e}")
    log(f"store summary {site}" + (" (dry run, nothing written)" if not write else ""), "warn" if st["errors"] else "info",
        {**st, "store_id": sid, "examples_added": ex_add, "examples_queued": ex_pend,
         "examples_estimated_dims": ex_nodims, "examples_existing": ex_exist, "errors_list": errs[:10], "partial": partial})
    if ex_nodims:
        log(f"added without dimensions from the site ({st['no_dims']}), typical sizes used", "warn",
            {"store_id": sid, "names": ex_nodims})
    if write:
        patch = {"last_run": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        if not partial and not st["capped"] and not st["errors"]:
            patch["options"] = {**opts, "sitemap_since": patch["last_run"]} if platform != "shopify" else opts
        rest("PATCH", f"sf_store_sources?store_id=eq.{sid}", json=patch)
    return st


def apply_approved():
    q = "sf_sync_pending?status=eq.approved&select=*" + (f"&store_id=eq.{STORE_ID}" if STORE_ID else "")
    rows = get_all(q)
    log("apply approved", data={"count": len(rows)})
    done, bad = 0, []
    for r in rows:
        try:
            cat = r.get("category_guess")
            if cat not in CATS:
                bad.append(f"{r['name']}: category '{cat}' is not valid, set category_guess first"); continue
            d = r.get("dims") or {}
            dims, est, _ = finalize_dims(cat, {k: d.get(k) for k in ("width", "depth", "height", "chaise", "side", "shape")})
            rec = {"name": r["name"], "category": cat, "dims": dims, "estimated": bool(d.get("estimated", est)) or est,
                   "price": r.get("price"), "images": (r.get("images") or [])[:4], "source_url": r["source_url"]}
            ex = rest("GET", f"sf_products?store_id=eq.{r['store_id']}&source_url=eq.{requests.utils.quote(r['source_url'], safe='')}&select=id")
            if ex:
                pid = ex[0]["id"]
            else:
                pid = rest("POST", "sf_products", json=product_row(r["store_id"], rec), headers={"Prefer": "return=representation"})[0]["id"]
            rest("PATCH", f"sf_sync_pending?id=eq.{r['id']}", json={"status": "applied", "applied_product_id": pid,
                                                                     "decided_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
            done += 1
        except Exception as e:
            bad.append(f"{r.get('name')}: {e}")
    log("apply approved done", "warn" if bad else "info", {"applied": done, "problems": bad[:20]})


def main():
    if not (URL and KEY):
        print("SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY missing"); sys.exit(1)
    if MODE not in ("dry_run", "write", "apply_approved"):
        print("MODE must be dry_run, write or apply_approved"); sys.exit(1)
    log("catalog sync start", data={"mode": MODE, "store_id": STORE_ID or None, "max_new": MAX_NEW})
    if MODE == "apply_approved":
        apply_approved(); return
    q = "sf_store_sources?enabled=is.true&select=*" + (f"&store_id=eq.{STORE_ID}" if STORE_ID else "")
    sources = rest("GET", q)
    totals = {}
    for src in sources:
        if time.time() - T0 > RUN_MIN * 60:
            log("time budget reached, remaining stores next run", "warn"); break
        try:
            totals[src["site_url"]] = sync_store(src)
        except Exception as e:
            log(f"store failed {src.get('site_url')}: {e}", "error", {"trace": traceback.format_exc()[-1500:]})
    log("catalog sync done", data={"mode": MODE, "stores": totals, "minutes": round((time.time() - T0) / 60, 1)})


if __name__ == "__main__":
    main()
