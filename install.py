#!/usr/bin/env python3
"""备份并恢复本机 Clash Guard，保留订阅、配置和历史节点池。

支持 macOS（launchd / SMAppService）与 Windows（任务计划程序）。
"""

import json
import locale
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from xml.sax.saxutils import escape

import clash_guard_compat as compat
from clash_guard_profile import active_profile

SOURCE = Path(__file__).resolve().parent
WORK = compat.WORK
STATE = compat.STATE
TASK_NAME = "ClashGuard"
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


def verify_enhancement(candidate, subscription):
    with tempfile.TemporaryDirectory(prefix="clash-guard-verify-") as tmp:
        staged = Path(tmp) / "enhancement.js"
        staged.write_text(candidate, encoding="utf-8")
        subprocess.run(
            [sys.executable, "-B", str(SOURCE / "verify-enhancement-script.py"),
             "--js", str(staged), "--subscription", str(subscription)], check=True)


def deploy(candidate, subscription, enhancement):
    """备份并部署脚本、配置、增强脚本。返回本次备份目录。"""
    files = (sorted(SOURCE.glob("*.py")) + sorted(SOURCE.glob("*.rb"))
             + sorted(SOURCE.glob("*.ps1")))
    files = [f for f in files if f.name not in ("install.py", "bootstrap.ps1")]
    for extra in ("clash-guard-ctl.sh", "clash-guard-ctl.ps1"):
        if (SOURCE / extra).is_file() and (SOURCE / extra) not in files:
            files.append(SOURCE / extra)

    if compat.IS_MAC:
        print('[步骤] 试运行分组规则', flush=True)
    verify_enhancement(candidate, subscription)

    if compat.IS_MAC:
        print('[步骤] 备份旧文件并安装程序', flush=True)
    WORK.mkdir(parents=True, exist_ok=True)
    STATE.mkdir(parents=True, exist_ok=True)
    with ExitStack() as locks:
        for path in (STATE / "worker.lock", WORK / ".safe-country-update.lock"):
            try:
                locks.enter_context(compat.locked(path, blocking=False))
            except BlockingIOError as exc:
                raise RuntimeError("守护正在维护节点，请在本轮结束后重试安装") from exc
        base = Path(os.environ.get("CLASH_GUARD_BACKUP_DIR") or STATE).expanduser()
        if not base.is_absolute():
            raise RuntimeError("请选择完整的备份文件夹路径。")
        try:
            base.mkdir(mode=0o700, parents=True, exist_ok=True)
            backup = Path(tempfile.mkdtemp(prefix="install-backup-", dir=base))
            # Finish all backups before replacing any installed file.
            for source in files:
                target = WORK / source.name
                if target.is_file():
                    shutil.copy2(target, backup / target.name)
            if enhancement.is_file():
                shutil.copy2(enhancement, backup / enhancement.name)
        except OSError as exc:
            raise RuntimeError(f"无法在所选文件夹完成备份：{base}。请检查空间和写入权限，或选择其他位置。尚未替换现有文件。") from exc
        print(f"本次备份文件夹：{backup}", flush=True)
        for source in files:
            target = WORK / source.name
            temporary = target.with_suffix(target.suffix + ".new")
            shutil.copyfile(source, temporary)
            if not compat.IS_WINDOWS:
                temporary.chmod(0o755 if target.suffix in (".sh", ".ps1") else 0o644)
            temporary.replace(target)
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
    return backup


def install_macos(candidate, subscription, enhancement):
    deploy(candidate, subscription, enhancement)
    print('[步骤] 注册 macOS 后台项', flush=True)
    subprocess.run(["/bin/bash", str(SOURCE / "build-registrar-app.sh")], check=True)
    print('[步骤] 确认并启动后台守护', flush=True)
    job = f"gui/{os.getuid()}/com.clashguard.agent"
    subprocess.run(["/bin/launchctl", "print", job], check=True, stdout=subprocess.DEVNULL)
    # 已经运行的任务继续执行。kickstart 不使用 -k。
    subprocess.run(["/bin/launchctl", "kickstart", job], check=True)
    print(f"安装完成。查看状态：{WORK / 'clash-guard-ctl.sh'} 状态")


def _run_schtasks(args):
    result = subprocess.run(["schtasks"] + args, capture_output=True, text=True,
                            encoding=locale.getpreferredencoding(False) or "mbcs",
                            errors="replace")
    return result


def install_windows(candidate, subscription, enhancement):
    deploy(candidate, subscription, enhancement)

    pythonw = compat.pythonw_exe()
    worker = WORK / "clash-guard-worker.py"
    (WORK / "clash-guard-runtime.json").write_text(
        json.dumps({"python": sys.executable, "pythonw": pythonw, "subscription": str(subscription)}, ensure_ascii=False, indent=2),
        encoding="utf-8")

    try:
        user = subprocess.check_output(["whoami"], text=True,
                                       encoding=locale.getpreferredencoding(False) or "mbcs",
                                       errors="replace").strip()
    except Exception as exc:
        raise RuntimeError("无法获取当前 Windows 用户名: %s" % exc) from exc

    for task, filename, script in (
        (TASK_NAME, "clash-guard-task.xml.example", worker),
        ("ClashGuardWatch", "clash-guard-watch.xml.example", WORK / "clash-guard-watch-win.py"),
    ):
        template = (SOURCE / "templates" / filename).read_text(encoding="utf-8")
        task_xml = (template.replace("__USER__", escape(user)).replace("__PYTHON__", escape(pythonw))
                    .replace("__WORKER__", escape(str(script))).replace("__WORK__", escape(str(WORK))))
        with tempfile.TemporaryDirectory(prefix="clash-guard-task-") as tmp:
            xml_path = Path(tmp) / "task.xml"
            xml_path.write_text(task_xml, encoding="utf-16")
            if task == "ClashGuardWatch":
                # Reinstall restarts the listener (not an active maintenance transaction).
                _run_schtasks(["/End", "/TN", task])
            created = _run_schtasks(["/Create", "/TN", task, "/XML", str(xml_path), "/F"])
            if created.returncode != 0:
                raise RuntimeError(f"注册 {task} 失败: " + (created.stderr or created.stdout).strip())

    run = _run_schtasks(["/Run", "/TN", "ClashGuardWatch"])
    if run.returncode != 0:
        raise RuntimeError("任务已注册，但订阅监听未启动；请检查任务状态并重新安装。")

    ctl = WORK / "clash-guard-ctl.ps1"
    print("安装完成。Windows 已启用订阅变化通知、登录补查和每日 12:30 检查。")
    print(f"查看状态（PowerShell）：powershell -ExecutionPolicy Bypass -File \"{ctl}\" 状态")


def install():
    if not compat.IS_WINDOWS and sys.platform != "darwin":
        raise RuntimeError("Clash Guard 守护安装仅支持 macOS 与 Windows")
    if compat.IS_MAC:
        print('[步骤] 检查订阅和绑定的分组脚本', flush=True)
    subscription, enhancement, _ = active_profile()
    if not subscription.is_file():
        raise RuntimeError("当前订阅文件尚未下载，请先在 Clash Verge 更新订阅")
    if compat.IS_WINDOWS:
        import clash_guard_api as api
        kind, address, _ = api.resolve_target()
        if kind != "tcp" or address.rpartition(":")[0] not in ("127.0.0.1", "localhost", "[::1]"):
            raise RuntimeError("请在 Clash Verge 开启绑定到 127.0.0.1 的 external-controller（不是系统代理端口），设置 secret 后重试")
        if not api.version_ok():
            raise RuntimeError("无法连接本地控制器，请检查内核、external-controller 和 secret；尚未部署")
        compat.mihomo_bin()
    candidate = prepare_enhancement(enhancement)
    if compat.IS_WINDOWS:
        install_windows(candidate, subscription, enhancement)
    else:
        install_macos(candidate, subscription, enhancement)


if __name__ == "__main__":
    compat.setup_console()
    try:
        install()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"安装未完成：{exc}")
