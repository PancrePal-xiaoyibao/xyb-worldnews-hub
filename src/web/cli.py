"""CLI entrypoint for launching the XYB WorldNews Hub configuration UI."""

from __future__ import annotations

import argparse
from pathlib import Path
import webbrowser

import uvicorn

from .app import create_app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xyb-hub-ui",
        description="Launch the local Web Config & Profile Management UI for XYB WorldNews Hub.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument(
        "--profiles-dir",
        default="profiles",
        help="Path to profiles directory (default: profiles)",
    )
    parser.add_argument(
        "-c",
        "--config",
        default="data/config.json",
        help="Path to config.json (default: data/config.json)",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="Open the UI in the default browser after starting",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    app = create_app(
        profiles_dir=Path(args.profiles_dir),
        config_path=Path(args.config),
    )
    url = f"http://{args.host}:{args.port}"
    print(f"XYB WorldNews Hub Config UI running at {url}")
    print(f"  Profiles dir : {Path(args.profiles_dir).resolve()}")
    print(f"  Config file  : {Path(args.config).resolve()}")
    if args.open:
        webbrowser.open(url)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
