#!/usr/bin/env python3
"""备份并恢复本机 Clash Guard，保留订阅、配置和历史节点池。"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

from clash_guard_profile import active_profile

SOURCE = Path(__file__).resolve().parent
WORK = Path.home() / ".local/share/clash-guard"
STATE = WORK.with_name("clash-guard-state")
AUTO_BLOCK = re.compile(r"/\* BEGIN AUTO (.*?) \*/.*?/\* END AUTO \1 \*/", re.S)


def prepare_enhancement(target):
    template = (SOURCE / "templates/profile-enhancement.template.js").read_text(encoding="utf-8")
    if not target.exists():
        return template
    original = target.read_text(encoding="utf-8")
    saved = {match[1]: match[0] for match in AUTO_BLOCK.finditer(original)}
    expected = {match[1] for match in AUTO_BLOCK.finditer(template)}
    if saved.keys() == expected:
        return AUTO_BLOCK.sub(lambda match: saved[match[1]], template)

    # 新建订阅的空脚本可以初始化。已有自定义脚本需要用户选择专供守护的绑定。
    code = re.sub(r"(?m)^\s*//.*$|/\*(?:[^*]|\*(?!/))*\*/", "", original).strip()
    if code and not re.fullmatch(
        r"function\s+main\s*\(\s*config(?:\s*,\s*profileName)?\s*\)"
        r"\s*\{\s*return\s+config\s*;?\s*\}", code
    ):
        raise RuntimeError("当前订阅绑定了自定义脚本，请先为 Clash Guard 绑定一个空的 Script 扩展")
    return template


def install():
    if sys.platform != "darwin":
        raise RuntimeError("Clash Guard 守护安装仅支持 macOS")
    subscription, enhancement, _ = active_profile()
    if not subscription.is_file():
        raise RuntimeError("当前订阅文件尚未下载，请先在 Clash Verge 更新订阅")
    candidate = prepare_enhancement(enhancement)
    files = sorted(SOURCE.glob("*.py")) + sorted(SOURCE.glob("*.rb"))
    files.remove(SOURCE / "install.py")
    files.append(SOURCE / "clash-guard-ctl.sh")

    with tempfile.TemporaryDirectory(prefix="clash-guard-verify-") as tmp:
        staged = Path(tmp) / "enhancement.js"
        staged.write_text(candidate, encoding="utf-8")
        subprocess.run(
            [sys.executable, "-B", str(SOURCE / "verify-enhancement-script.py"),
             "--js", str(staged), "--subscription", str(subscription)], check=True
        )

    WORK.mkdir(parents=True, exist_ok=True)
    STATE.mkdir(parents=True, exist_ok=True)
    with ExitStack() as locks:
        for path in (STATE / "worker.lock", WORK / ".safe-country-update.lock"):
            lock = locks.enter_context(path.open("a"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("守护正在维护节点，请在本轮结束后重试安装") from exc
        backup = Path(tempfile.mkdtemp(prefix="install-backup-", dir=STATE))
        for source in files:
            target = WORK / source.name
            if target.is_file():
                shutil.copy2(target, backup / target.name)
            temporary = target.with_suffix(target.suffix + ".new")
            shutil.copyfile(source, temporary)
            temporary.chmod(0o755 if target.suffix == ".sh" else 0o644)
            temporary.replace(target)
        if enhancement.exists():
            shutil.copy2(enhancement, backup / enhancement.name)
        temporary = enhancement.with_suffix(".js.new")
        temporary.write_text(candidate, encoding="utf-8")
        temporary.replace(enhancement)

        config = WORK / "clash-guard-required-config.json"
        if not config.exists():
            shutil.copyfile(SOURCE / "config.example.json", config)
        trigger = WORK / ".subscription-trigger-state.json"
        if not (WORK / "country-groups.json").is_file():
            # 新安装或国家组状态丢失时，使用现有订阅补跑一次，无需先重新下载。
            trigger.write_text(json.dumps({"hash": "needs-rebuild"}), encoding="utf-8")
    print(f"本次安装备份位于 {backup}", flush=True)

    subprocess.run(["/bin/bash", str(SOURCE / "build-registrar-app.sh")], check=True)
    job = f"gui/{os.getuid()}/com.clashguard.agent"
    subprocess.run(["/bin/launchctl", "print", job], check=True, stdout=subprocess.DEVNULL)
    # 已经运行的任务继续执行。kickstart 不使用 -k。
    subprocess.run(["/bin/launchctl", "kickstart", job], check=True)
    print(f"安装完成。查看状态：{WORK / 'clash-guard-ctl.sh'} 状态")


if __name__ == "__main__":
    try:
        install()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"安装未完成：{exc}")
