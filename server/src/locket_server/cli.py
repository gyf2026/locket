"""命令行入口 locket。任务 5.4 补全其余子命令。"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from .config import load_config


def _utf8_stdio() -> None:
    """Windows 控制台默认不是 UTF-8,中文会乱码。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")


def cmd_llm_setup(args: argparse.Namespace) -> int:
    from .llm_setup import run_setup

    cfg = load_config()
    config_path = Path(args.config) if args.config else (cfg.config_path or Path("locket.toml"))
    return run_setup(
        ask=input,
        ask_secret=getpass.getpass,
        say=print,
        config_path=config_path,
        env_path=config_path.parent / ".env",
        target=args.model,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="locket", description="Locket:给所有 Agent 共用的本地记忆中心")
    sub = parser.add_subparsers(dest="command", required=True)

    llm = sub.add_parser("llm", help="LLM 配置").add_subparsers(dest="llm_command", required=True)
    setup = llm.add_parser("setup", help="交互式配置 OpenAI 兼容的 LLM")
    setup.add_argument("--model", default="GLM 5.4", help="要选择的模型名称(默认 GLM 5.4)")
    setup.add_argument("--config", help="写入的配置文件路径(默认 locket.toml)")
    setup.set_defaults(func=cmd_llm_setup)
    return parser


def main(argv: list[str] | None = None) -> None:
    _utf8_stdio()
    args = build_parser().parse_args(argv)
    sys.exit(args.func(args))
