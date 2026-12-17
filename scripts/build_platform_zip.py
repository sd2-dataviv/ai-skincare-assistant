"""Build the zip to upload to WorkflowHub as an application: var/ai-skincare-assistant-workflowhub.zip.

    python scripts/build_platform_zip.py

Packs the project's files (those git tracks or would track) and the root .env, which docker-compose.yml needs. Local
files never go in: backend/.env, virtual environments, node_modules, dist, var, e2e. Prints no secret values.
"""
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "var" / "ai-skincare-assistant-workflowhub.zip"
PREFIX = "ai-skincare-assistant/"
SKIP = ("e2e/", "samples/", "var/")
BINARY = {".png", ".jpg", ".jpeg", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".wasm", ".bin", ".mp4", ".wav", ".zip"}
MUST_HAVE = ("node.yaml", "docker-compose.yml", ".env", "backend/Dockerfile", "frontend/Dockerfile",
             "frontend/nginx.conf", "frontend/package-lock.json")


def main() -> int:
    env_file = ROOT / ".env"
    if not env_file.is_file():
        print("No .env in the project folder: copy .env.example to .env and fill it in first.")
        return 1
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                            check=True, capture_output=True).stdout.decode().split("\0")
    files = sorted({f for f in listed if f and not f.startswith(SKIP) and (ROOT / f).is_file()} | {".env"})
    missing = [f for f in MUST_HAVE if f not in files]
    secrets = [f for f in files if Path(f).name.startswith(".env") and f not in (".env", ".env.example", "backend/.env.example")]
    if missing or secrets:
        print(f"Not built. Missing: {missing or 'none'}; unexpected settings files: {secrets or 'none'}")
        return 1
    OUT.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            data = (ROOT / f).read_bytes()
            if Path(f).suffix.lower() not in BINARY and b"\0" not in data:
                data = data.replace(b"\r\n", b"\n")  # Windows line endings break settings and scripts on Linux
            z.writestr(PREFIX + f, data)
    print(f"{OUT}\n{len(files)} files, {OUT.stat().st_size / 1e6:.1f} MB")
    if not re.search(r"^LLM_API_KEY=[^\s#]", env_file.read_text(encoding="utf-8"), flags=re.M):
        print("NOTE: LLM_API_KEY is empty in .env, so the scripted assistant will answer. Add the key and run this again.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
