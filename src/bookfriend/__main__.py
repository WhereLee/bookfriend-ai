from __future__ import annotations

import argparse
import os
import sys


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="bookfriend",
        description="Local single-user harness with a local web UI.",
    )
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args(raw)

    from .local.config import LocalSettings

    if args.host is not None:
        os.environ["HARNESS_HOST"] = args.host
    if args.port is not None:
        os.environ["HARNESS_PORT"] = str(args.port)
    if args.data_dir is not None:
        os.environ["HARNESS_DATA_DIR"] = args.data_dir
    try:
        settings = LocalSettings.from_env()
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    from .local.config import DEFAULT_SHUTDOWN_GRACE_S
    from .local.server import LocalServer

    import uvicorn

    if args.reload:
        uvicorn.run(
            "bookfriend.composition:create_app",
            factory=True,
            host=settings.host,
            port=settings.port,
            reload=True,
            timeout_graceful_shutdown=DEFAULT_SHUTDOWN_GRACE_S,
        )
        return 0
    config = uvicorn.Config(
        "bookfriend.composition:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        timeout_graceful_shutdown=DEFAULT_SHUTDOWN_GRACE_S,
    )
    server = LocalServer(config)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    return 0 if server.started else 3


if __name__ == "__main__":
    raise SystemExit(main())
