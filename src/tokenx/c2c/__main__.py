"""CLI entrypoint for launching the TokenX v0.1 C2C local simulated exchange."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from tokenx.c2c.api import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="TokenX v0.1 C2C Token Plan Quota Market")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument("--db", default="data/c2c/tokenx_c2c.db", help="SQLite DB path")
    parser.add_argument("--web-dist", default=None, help="Optional web/dist directory path")
    args = parser.parse_args()

    db_path = Path(args.db)
    app = create_app(db_path=db_path, web_dist_dir=args.web_dist)
    print(f"[TokenX v0.1 C2C] SQLite DB : {db_path.resolve()}")
    print(f"[TokenX v0.1 C2C] Terminal  : http://{args.host}:{args.port}/")
    print("[TokenX v0.1 C2C] Mode      : SIMULATED (no real API/payment access)")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
