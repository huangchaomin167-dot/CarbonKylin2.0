"""Serve offline fixtures on stdin/stdout. No switch can enable real submission."""
import argparse
import sys
from pathlib import Path

from .protocol import ToolSession, serve_stdio


def main():
    parser = argparse.ArgumentParser(description="Local synthetic compute tools via MCP stdio")
    parser.add_argument("--root", type=Path, required=True, help="dedicated workspace for this client")
    args = parser.parse_args()
    serve_stdio(ToolSession(args.root), sys.stdin, sys.stdout)


if __name__ == "__main__":
    main()
