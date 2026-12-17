from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw[:1] == ["journal"]:
        from .journal_cli import main as journal_main

        return journal_main(raw[1:])
    parser = argparse.ArgumentParser(
        prog="bookfriend",
        description=(
            "Book Friend web server."
            "（Journal 回填/对账：bookfriend journal backfill --help）"
        ),
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args(raw)

    import uvicorn

    uvicorn.run(
        "bookfriend.server:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
