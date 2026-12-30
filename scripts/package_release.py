"""Create a source bundle from the reviewed Git index, without private files."""
from pathlib import Path
import hashlib
import subprocess

ROOT = Path(__file__).resolve().parents[1]

def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT).decode().strip()

def main():
    if git("diff", "--name-only") or git("ls-files", "--others", "--exclude-standard"):
        raise SystemExit("Review and stage all intended files first.")
    tree = git("write-tree")
    paths = git("ls-tree", "-r", "--name-only", "-z", tree).strip("\0").split("\0")
    for name in paths:
        p = Path(name.lower())
        if (set(p.parts) & {"node_modules", ".next", "recordings", ".venv", ".data", "__pycache__"}
            or (p.name.startswith(".env") and name != ".env.example") or p.suffix in {".pem", ".env", ".key", ".pfx", ".log", ".bak"}
            or p.name in {"voice_access.json", "fast_inbound.json", "coached_routes.json"}
            or name.startswith("apps/voice-engine/data/")):
            raise SystemExit("Private or generated path in release: " + name)
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    bundle = out / f"callwise-{tree[:12]}.tar.gz"
    git("archive", "--format=tar.gz", "--output", str(bundle), tree)
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    Path(str(bundle) + ".sha256").write_bytes(f"{digest}  {bundle.name}\n".encode())
    print(bundle.name, len(paths), "source files")

if __name__ == "__main__":
    main()
