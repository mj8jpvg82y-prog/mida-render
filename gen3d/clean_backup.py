"""Delete the Dec 4 originals in sf-models/backup/ (owner's approval, Dec 23). STEP=save downloads them all to ./old first;
STEP=delete removes exactly those files, and only when every check passes."""
import os, sys, json, glob, requests
URL, KEY = os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"]
H = {"apikey": KEY, "Authorization": f"Bearer {KEY}"}
EXPECT = int(os.environ["EXPECT"])

def ls(prefix):
    out = []
    while True:
        r = requests.post(f"{URL}/storage/v1/object/list/sf-models", headers=H, json={"prefix": prefix, "limit": 1000, "offset": len(out)}, timeout=60)
        r.raise_for_status(); j = r.json(); out += j
        if len(j) < 1000: return out

files = {}
for d in ls("backup"):
    if d.get("id") is None:
        for f in ls(f"backup/{d['name']}"):
            if f.get("id"): files[f"backup/{d['name']}/{f['name']}"] = f
print("backup files:", len(files))
assert len(files) == EXPECT, "unexpected number of files"
assert all(k.startswith("backup/") and k.endswith(".glb") and f["created_at"].startswith("2026-12-04") for k, f in files.items())
r = requests.get(f"{URL}/rest/v1/sf_products?glb_url=like.*sf-models/backup/*&select=id", headers=H, timeout=60); r.raise_for_status()
assert r.json() == [], "a product still uses a backup file"
live = {}
for k in files:
    d = k.split("/")[1]
    live.setdefault(d, {f["name"]: int((f.get("metadata") or {}).get("size") or 0) for f in ls(d)})
missing = [k for k in files if live[k.split("/")[1]].get(k.split("/")[2], 0) < 10000]
assert not missing, f"no current file for {missing[:5]}"
if os.environ["STEP"] == "save":
    for k, f in files.items():
        g = requests.get(f"{URL}/storage/v1/object/public/sf-models/{k}", timeout=300); g.raise_for_status()
        assert len(g.content) == int(f["metadata"]["size"]), k
        p = "old/" + k[7:]; os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "wb").write(g.content)
    print("saved", len(files))
else:
    assert len(glob.glob("old/*/*.glb")) == EXPECT
    names = sorted(files)
    for i in range(0, len(names), 50):
        r = requests.delete(f"{URL}/storage/v1/object/sf-models", headers=H, json={"prefixes": names[i:i + 50]}, timeout=120)
        r.raise_for_status(); print("deleted", len(r.json()))
