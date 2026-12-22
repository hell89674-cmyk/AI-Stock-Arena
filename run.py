"""Run the local API and built web client."""

import sys
from pathlib import Path

import uvicorn

if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    if not (root / "dist/index.html").exists():
        raise SystemExit("请先执行 npm ci 和 npm run build")
    if (root / ".deps").is_dir():
        sys.path.append(str(root / ".deps"))
    uvicorn.run("arena.main:app", host="127.0.0.1", port=8000)
