"""CLI 入口：python -m deskpet / deskpet。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .app import AppConfigError, run
from .character import CharacterPackError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deskpet", description="Windows 桌面宠物")
    parser.add_argument(
        "--config",
        default=str(Path(__file__).resolve().parents[2] / "config" / "deskpet.json"),
        help="配置文件路径",
    )
    args = parser.parse_args(argv)
    try:
        return run(args.config)
    except (AppConfigError, CharacterPackError, OSError) as exc:
        print(f"deskpet: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
