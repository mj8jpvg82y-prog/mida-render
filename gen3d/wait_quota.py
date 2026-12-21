"""Wait for the daily HF quota so none of it is left unused.
If GPU time is left now: return at once. If it renews within MAX_WAIT_MIN: sleep until then and return.
Otherwise sleep MAX_WAIT_MIN and print skip=1 (the next run in the chain waits again)."""
import os, sys, time
sys.path.insert(0, os.path.dirname(__file__))
import gen3d as g

MAX_WAIT = 60 * float(os.environ.get("MAX_WAIT_MIN") or 270)
used, resets = g.quota_window()
left = g.QUOTA_S - used - g.MARGIN_S
out = open(os.environ.get("GITHUB_OUTPUT") or os.devnull, "a")
if left >= g.RESERVE_S or resets is None:
    print(f"quota left now: {left/60:.1f} min"); out.write("skip=0\n"); sys.exit(0)
wait = resets + 90 - time.time()
if wait <= MAX_WAIT:
    print(f"quota renews in {wait/60:.0f} min, waiting"); time.sleep(max(0, wait)); out.write("skip=0\n")
else:
    print(f"quota renews in {wait/60:.0f} min, waiting {MAX_WAIT/60:.0f} min and handing over to the next run")
    time.sleep(MAX_WAIT); out.write("skip=1\n")
