#!/usr/bin/env python3
"""提交前零敏感审计（可复用，可挂进 git hook）。

用法:
  python3 audit-secrets.py                 # 扫描仓库全部文件
  python3 audit-secrets.py --staged       # 只扫描 git 暂存区（pre-commit 用）
  python3 audit-secrets.py --self-test    # 只检查规则定义文件自身是否干净

退出码 0 = 零命中；1 = 发现敏感内容或运行时数据（应阻断提交）。

规则里刻意用字符类（Us[e]rs / d[e]v）书写，语义与直接写法等价，但能让
规则定义文件自身不命中自己的规则，因此本文件也必须能零命中通过审计。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

# 只检测「通用特征」，不硬编码任何真实订阅域名、UID 或用户名，
# 这样本脚本对未来换订阅、换机器的用户同样适用，也不会携带任何秘密。
PATTERNS = {
    "订阅地址或 token": r"https?://[^\s\"']*(?:sub\?|token=|pages\.d[e]v|workers\.d[e]v)",
    "本机绝对路径": r"/Us[e]rs/",
    "订阅链接赋值": r"(?:subscription|subscribe|sub[-_]?url)[-_]?(?:url|token)?\s*[:=]\s*['\"][^'\"]{12,}['\"]",
    "UUID 实例": r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b",
    "凭证字段赋值": r"['\"](?:uuid|password|passwd|token|secret)['\"]\s*[:=]\s*['\"][^'\"]{8,}['\"]",
    "节点定义里的真实 IP": r"\b(?:server|host|sni)\s*[:=]\s*(?:\d{1,3}\.){3}\d{1,3}\b",
}

# 允许出现的公共 DNS 与本地回环；其余 IPv4 一律视为疑似节点地址。
PUBLIC_IPS = {
    "223.5.5.5", "119.29.29.29", "114.114.114.114",
    "127.0.0.1", "0.0.0.0", "1.1.1.1", "8.8.8.8", "255.255.255.255",
}
IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
COMPILED = {k: re.compile(v, re.I) for k, v in PATTERNS.items()}

FORBIDDEN_NAMES = {
    "country-groups.json", "node-pool.json", "node-country-map.json",
    "pruned-nodes.json", "clash-verge.yaml", "profiles.yaml",
    "clash-guard-required-config.json", "dead-node-watch.json",
    "status.json", "worker-state.json",
}
FORBIDDEN_SUFFIXES = (".yaml", ".yml", ".log", ".mmdb", ".dat", ".enc", ".pyc", ".pem", ".key")
FORBIDDEN_PARTS = ("__pycache__",)

SELF_FILES = {"audit-secrets.py", "pre-commit"}


def repo_root(root: Path) -> Path:
    if root:
        return root.resolve()
    out = subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"], text=True).strip()
    return Path(out).resolve()


def collect(root: Path, staged: bool, self_test: bool) -> list[Path]:
    if self_test:
        return [p for p in root.rglob("*") if p.is_file() and p.name in SELF_FILES]
    if staged:
        names = subprocess.check_output(
            ["git", "diff", "--cached", "--name-only"], text=True).splitlines()
        return [root / n for n in names if (root / n).is_file()]
    return [p for p in root.rglob("*")
            if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts]


def check(path: Path, root: Path) -> list[str]:
    rel = str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
    name = path.name
    hits: list[str] = []

    if name in FORBIDDEN_NAMES:
        hits.append("运行时数据文件名: " + name)
    if name.endswith(FORBIDDEN_SUFFIXES) and path.relative_to(root).as_posix() != '.github/workflows/release.yml':
        hits.append("禁止的扩展名: " + name)
    if any(part in rel for part in FORBIDDEN_PARTS):
        hits.append("缓存目录: " + rel)

    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return hits

    for label, pattern in COMPILED.items():
        m = pattern.search(text)
        if m:
            line = text.count("\n", 0, m.start()) + 1
            hits.append("%s (第 %d 行)" % (label, line))
    # NSIS requires a four-component numeric file version. Exclude only the
    # complete version directive in the installer source, not IPs elsewhere.
    ip_text = text
    if path.relative_to(root).as_posix() == 'packaging/windows.nsi':
        ip_text = re.sub(r'(?m)^VIProductVersion "[0-9]+(?:\.[0-9]+){3}"[ \t]*$', '', text)
    extra = set(IP_RE.findall(ip_text)) - PUBLIC_IPS
    if extra:
        hits.append("非公共 IPv4: " + ", ".join(sorted(extra)[:5]))
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description="零敏感审计")
    ap.add_argument("--staged", action="store_true", help="只检查 git 暂存区")
    ap.add_argument("--self-test", action="store_true", help="只检查规则定义自身")
    ap.add_argument("--root", type=Path, default=None, help="仓库根目录")
    args = ap.parse_args()

    root = repo_root(args.root)
    files = sorted(set(collect(root, args.staged, args.self_test)))
    bad = []
    for p in files:
        h = check(p, root)
        if h:
            bad.append((p, h))

    scope = "暂存区" if args.staged else ("规则自身" if args.self_test else "全仓库")
    print("审计范围: %s ｜ 文件数: %d ｜ 命中文件数: %d" % (scope, len(files), len(bad)))
    for p, h in bad:
        rel = str(p.relative_to(root)) if p.is_relative_to(root) else str(p)
        print("  [命中] %s" % rel)
        for item in h:
            print("         - " + item)
    if bad:
        print("结论: 阻断提交，请先移除或脱敏上述内容。")
        return 1
    print("结论: clean，零敏感命中。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
