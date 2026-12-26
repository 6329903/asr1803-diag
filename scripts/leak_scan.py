import ipaddress
import os
import re
import sys
from pathlib import Path

# 禁止出现的品牌、服务器、解控与密钥关键词。
BANNED_TOKENS = (
    "method=set",
    "write_elink",
    "set_file",
    "CSN3_",
    "Block_",
    "blockArmed",
    "custom_fw",
    "chuseniao",
    # 中文品牌名「出色鸟」由品牌所有者明确要求显示在两端页面的联系小字中，
    # 不再作为泄露关键词；域名与拼音标识仍然禁止。
    "chuseniao.com.cn",
    "192.144.143.26",
    "server_url",
    "ca.crt",
    "asset-secret",
)

BANNED_SUFFIXES = (
    ".jks",
    ".keystore",
    ".p12",
    ".pfx",
    ".pem",
    ".key",
    ".inf",
    ".sys",
    ".cat",
)

SKIP_DIR_NAMES = {
    ".git",
    ".venv",
    "dist",
    "build",
    "__pycache__",
    ".gradle",
    ".superpowers",
}

# ``pc/resources/驱动`` is a local, gitignored packaging payload (vendor
# driver binaries fetched at build time), never part of a public export.
SKIP_DIR_PATHS = {"docs/superpowers", "pc/resources/驱动"}

# 本文件与其测试包含关键词列表，扫描时跳过。
SELF_PATHS = (
    Path(__file__).resolve(),
    Path(__file__).resolve().parents[1] / "pc" / "tests" / "test_leak_scan.py",
)

# 可安全出现的 IP：本机、设备默认地址、默认连通性探测目标。
ALLOWED_IPS = {"127.0.0.1", "192.168.1.1", "223.5.5.5"}

IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")


def is_skipped_dir(rel_dir: str, name: str) -> bool:
    rel = name if rel_dir == "." else f"{rel_dir}/{name}"
    return name in SKIP_DIR_NAMES or rel in SKIP_DIR_PATHS


def read_text(path: Path) -> str | None:
    data = path.read_bytes()
    if b"\x00" in data:
        return None
    return data.decode("utf-8", errors="replace")


def find_ips(text: str) -> list[str]:
    hits = []
    for match in IPV4_RE.finditer(text):
        raw = match.group(0)
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if ip.is_global and raw not in ALLOWED_IPS:
            hits.append(raw)
    return hits


def scan_file(path: Path) -> list[str]:
    if path.suffix.lower() in BANNED_SUFFIXES:
        return [path.suffix.lower()]
    text = read_text(path)
    if text is None:
        return []
    hits = [token for token in BANNED_TOKENS if token in text]
    hits.extend(find_ips(text))
    return list(dict.fromkeys(hits))


def scan(root: Path) -> list[tuple[Path, str]]:
    findings = []
    self_paths = {p.resolve() for p in SELF_PATHS}
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        dirnames[:] = sorted(d for d in dirnames if not is_skipped_dir(rel_dir, d))
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.resolve() in self_paths:
                continue
            for token in scan_file(path):
                findings.append((path, token))
    return findings


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(argv) != 2:
        print(f"usage: {Path(argv[0]).name} <path>", file=sys.stderr)
        return 2
    root = Path(argv[1]).resolve()
    if not root.is_dir():
        print(f"not a directory: {argv[1]}", file=sys.stderr)
        return 2
    findings = scan(root)
    for path, token in findings:
        print(f"{path.relative_to(root).as_posix()}: {token}")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
