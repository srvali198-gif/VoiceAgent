"""Read-only checks for a single Callwise host. Exit nonzero on any failure."""
from concurrent.futures import ThreadPoolExecutor
from urllib.request import build_opener, ProxyHandler
import json
import shutil
import sys
from pathlib import Path

CHECKS = {"dashboard": "3000/login", "backend": "8001/health",
          "gateway": "8002/health", "voice": "8000/health", "ready": "8000/ready"}

def check(item):
    label, route = item
    try:
        with build_opener(ProxyHandler({})).open("http://127.0.0.1:" + route, timeout=5) as r:
            if label == "voice" and "--idle" in sys.argv:
                active = json.load(r).get("active_sessions")
                return label, f"{active} active sessions", r.status == 200 and active == 0
            return label, str(r.status), r.status == 200
    except (OSError, ValueError) as exc:
        return label, type(exc).__name__, False

def main():
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(check, CHECKS.items()))
    disk = shutil.disk_usage(Path.cwd())
    results.append(("disk", f"{disk.free/2**30:.2f} GiB free", disk.free >= max(2**31, disk.total // 10)))
    for service, detail, ok in results:
        print("OK" if ok else "CHECK", service, detail)
    return int(any(not row[2] for row in results))

if __name__ == "__main__":
    sys.exit(main())
