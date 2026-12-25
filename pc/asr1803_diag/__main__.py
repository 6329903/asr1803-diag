"""Command line entry point for the ASR 1803 diagnostic tool.

Usage:

* no arguments / ``--serve``: start the loopback-only web UI and open a browser;
* ``--selfcheck [--json]``: read the device once and print the self-check result;
* ``--pcc``: read the PCC/QCI data from the AT port once and print it.

The tool is read-only. This module only orchestrates the existing pieces; all
device, parser, engine and server logic lives in the sibling modules.

Absolute imports are used on purpose: PyInstaller runs this file as the
``__main__`` script, where package-relative imports would fail.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import webbrowser
from pathlib import Path

from asr1803_diag import __version__
from asr1803_diag.config import (
    Config,
    load_config,
    validate_device_base,
)
from asr1803_diag.device import DeviceClient, DeviceError
from asr1803_diag.pcc import PccMonitor
from asr1803_diag.selfcheck import run_selfcheck
from asr1803_diag.instance import close_previous_instances
from asr1803_diag.server import LocalServer
from asr1803_diag.update import cleanup_old_executables

APP_NAME = "asr1803-diag"


def _force_utf8_stdio() -> None:
    """Make stdout/stderr UTF-8 so piped JSON survives a non-UTF-8 console."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass


def _resource_root() -> Path:
    """Return the directory that holds bundled resources.

    From source this is the repository root; in a PyInstaller one-file bundle
    it is the temporary extraction directory (``sys._MEIPASS``).
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        return Path(meipass)
    return Path(__file__).resolve().parents[2]


def _rules_path() -> Path:
    return _resource_root() / "shared" / "rules.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_NAME,
        description="ASR 1803 随身 WiFi 只读检测工具（不修改设备配置）",
    )
    parser.add_argument(
        "--selfcheck", action="store_true", help="执行一次自检后退出"
    )
    parser.add_argument(
        "--json", action="store_true", help="自检结果以 JSON 输出（配合 --selfcheck）"
    )
    parser.add_argument(
        "--device-url", metavar="URL", help="覆盖配置中的设备地址（测试/高级用途）"
    )
    parser.add_argument(
        "--pcc", action="store_true", help="从 AT 串口读取一次 PCC/QCI 后退出"
    )
    parser.add_argument(
        "--serve", action="store_true", help="启动本地页面服务（默认行为）"
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="启动服务时不自动打开浏览器"
    )
    parser.add_argument(
        "--config", metavar="PATH", help="使用指定的配置文件路径"
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    cleanup_old_executables()
    args = build_parser().parse_args(argv)

    try:
        config = load_config(Path(args.config) if args.config else None)
    except ValueError as exc:
        print(f"设备配置读取失败：{exc}", file=sys.stderr)
        return 1

    if args.device_url is not None:
        try:
            config.device_base = validate_device_base(args.device_url)
        except ValueError as exc:
            print(f"设备地址无效：{exc}", file=sys.stderr)
            return 2

    try:
        config.device_base = validate_device_base(config.device_base)
    except ValueError as exc:
        print(f"设备地址无效：{exc}", file=sys.stderr)
        return 2

    if args.selfcheck:
        return _run_selfcheck(config, as_json=args.json)
    if args.pcc:
        return _run_pcc(config)
    return _run_serve(
        config,
        config_path=Path(args.config) if args.config else None,
        open_browser=not args.no_browser,
    )


# -- self-check ---------------------------------------------------------
def _load_rules() -> dict:
    path = _rules_path()
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"无法读取检测规则：{path}") from exc
    except ValueError as exc:
        raise ValueError(f"检测规则不是合法 JSON：{path}") from exc


def _run_selfcheck(config: Config, *, as_json: bool) -> int:
    try:
        rules = _load_rules()
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    device = None
    try:
        device = DeviceClient(config.device_base)
        result = run_selfcheck(device, rules)
    except DeviceError as exc:
        print(f"自检失败：{exc}", file=sys.stderr)
        return 1
    finally:
        _close(device)

    if as_json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        _print_selfcheck(result)
    return 1 if result.get("status") == "fail" else 0


def _print_selfcheck(result: dict) -> None:
    print(f"总体结论：{result.get('summary', '')}")
    for item in result.get("items", []):
        print(
            f"- [{item.get('status')}] {item.get('label')}："
            f"{item.get('value')}（{item.get('next_action')}）"
        )


# -- PCC -----------------------------------------------------------------
def _run_pcc(config: Config) -> int:
    monitor = PccMonitor(config)
    try:
        state = monitor.poll_once()
    finally:
        monitor.stop()

    print(json.dumps(state, ensure_ascii=False, indent=2))
    if not state.get("enabled"):
        print(
            "PCC 功能不可用：缺少 pyserial 组件，"
            "请安装 requirements-optional.txt 后重试",
            file=sys.stderr,
        )
        return 1
    if not state.get("ok"):
        message = state.get("error") or "未读取到 PCC 数据"
        print(f"PCC 读取失败：{message}", file=sys.stderr)
        return 1
    return 0


# -- serve ---------------------------------------------------------------
def _run_serve(
    config: Config, *, config_path: Path | None, open_browser: bool
) -> int:
    # Single instance: close other running copies of this exe so an old
    # window cannot keep holding the COM port or the executable file.
    close_previous_instances()
    monitor = PccMonitor(config) if config.pcc_enabled else None
    server = LocalServer(
        config,
        pcc=monitor,
        rules_path=_rules_path(),
        config_path=config_path,
    )
    try:
        base_url, token = server.start()
        url = f"{base_url}/#token={token}"
        print(f"本地页面已启动：{url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        _wait_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
        if monitor is not None:
            monitor.stop()
    return 0


def _wait_forever() -> None:
    """Block until Ctrl+C without busy-waiting; patched out in tests."""
    event = threading.Event()
    try:
        while True:
            event.wait(1.0)
    except KeyboardInterrupt:
        return


def _close(device) -> None:
    close = getattr(device, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # cleanup must not mask the result
            pass


if __name__ == "__main__":
    sys.exit(main())
