"""跨平台适配层：路径、外部工具、文件锁、进程管理。

macOS 与 Windows 共用同一套守护脚本，平台差异集中在这里：
  * Clash Verge Rev 数据目录（macOS: ~/Library/Application Support；Windows: %APPDATA%）；
  * mihomo 内核二进制、Ruby、Node.js、curl 的定位；
  * 文件互斥锁（macOS 用 fcntl.flock；Windows 用 msvcrt.locking）；
  * 进程树终止（macOS 用进程组信号；Windows 用 taskkill /T /F）。
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

HOME = Path.home()
TMP = Path(tempfile.gettempdir()) if IS_WINDOWS else Path("/tmp")
WORK = Path(os.environ.get("CLASH_GUARD_WORK") or (HOME / ".local/share/clash-guard"))
STATE = Path(os.environ.get("CLASH_GUARD_STATE") or (HOME / ".local/share/clash-guard-state"))

VERGE_ID = "io.github.clash-verge-rev.clash-verge-rev"
MIHOMO_MISSING = (
    "找不到 mihomo 内核（verge-mihomo）。请确认已安装 Clash Verge Rev；"
    "若安装在自定义目录，请在 clash-guard-required-config.json 中填写 mihomo_path"
)


def setup_console():
    """让无法编码的字符（例如 Windows 控制台的 emoji）降级输出而不是抛错。"""
    for stream in (sys.stdout, sys.stderr):
        if stream is None:
            continue
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def _verge_candidates():
    if IS_WINDOWS:
        bases = [os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")]
        return [Path(base) / VERGE_ID for base in bases if base]
    if IS_MAC:
        return [HOME / "Library/Application Support" / VERGE_ID]
    data_home = os.environ.get("XDG_DATA_HOME") or str(HOME / ".local/share")
    return [Path(data_home) / VERGE_ID]


def verge_dir():
    override = os.environ.get("CLASH_VERGE_DIR")
    if override:
        return Path(override)
    candidates = _verge_candidates()
    if not candidates:
        return HOME / ".config" / VERGE_ID
    for path in candidates:
        if path.is_dir():
            return path
    return candidates[0]


def _first_executable(candidates):
    for item in candidates:
        if not item:
            continue
        path = Path(str(item))
        try:
            if path.is_file() and (IS_WINDOWS or os.access(path, os.X_OK)):
                return str(path)
        except OSError:
            continue
    return ""


def _bundled_root():
    # Derive from the running interpreter, including pythonw in Scheduled Tasks.
    exe = Path(sys.executable).absolute()
    for parent in exe.parents:
        if parent.name.startswith('offline-') and parent.parent.name == 'clash-guard-runtimes':
            return parent
    return None


def ruby_exe():
    root = _bundled_root()
    if root:
        return _first_executable([root / 'ruby/bin/ruby.exe' if IS_WINDOWS else '/usr/bin/ruby'])
    candidates = [os.environ.get("RUBY"), os.environ.get("RUBY_HOME"),
                  shutil.which("ruby"), shutil.which("ruby.exe")]
    if IS_WINDOWS:
        patterns = [
            r"C:\Ruby*\bin\ruby.exe",
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ruby*", "bin", "ruby.exe"),
            os.path.join(HOME, "scoop", "shims", "ruby.exe"),
            os.path.join(HOME, ".workbuddy", "binaries", "ruby", "**", "ruby.exe"),
            os.path.join(HOME, "AppData", "Local", "Programs", "Ruby*", "bin", "ruby.exe"),
            os.path.join(HOME, ".rbenv", "versions", "*", "bin", "ruby.exe"),
        ]
        for pattern in patterns:
            try:
                candidates += sorted(glob.glob(pattern, recursive=True), reverse=True)
            except OSError:
                pass
    else:
        candidates += ["/usr/bin/ruby", "/opt/homebrew/bin/ruby", "/usr/local/bin/ruby"]
    # RUBY / RUBY_HOME 可能指向目录
    expanded = []
    for item in candidates:
        if not item:
            continue
        path = Path(str(item))
        expanded.append(str(path / "bin/ruby") if path.is_dir() else str(item))
        if IS_WINDOWS and path.is_dir():
            expanded.append(str(path / "bin/ruby.exe"))
    return _first_executable(expanded)


def ruby_cmd(*args):
    """返回可直接交给 subprocess 的 Ruby 命令；统一强制 UTF-8 读写。"""
    exe = ruby_exe()
    if not exe:
        raise RuntimeError(
            "找不到 ruby。macOS 请确认系统自带 /usr/bin/ruby；"
            "Windows 请先安装 Ruby，例如：winget install RubyInstallerTeam.Ruby.3.3")
    return [exe, "-EUTF-8:UTF-8"] + list(args)


def node_exe():
    root = _bundled_root()
    if root:
        return _first_executable([root / ('node/node.exe' if IS_WINDOWS else 'node/bin/node')])
    candidates = [os.environ.get("NODE"), shutil.which("node"), shutil.which("node.exe"),
                  str(HOME / ".local/bin/node")]
    patterns = [
        ".nvm/versions/node/*/bin/node",
        ".volta/tools/image/node/*/bin/node",
        ".workbuddy/binaries/node/versions/*/bin/node",
    ]
    if IS_MAC:
        candidates.append(str(HOME / ".local/share/clash-guard-runtimes/node/bin/node"))
    if IS_WINDOWS:
        patterns += [
            "AppData/Roaming/nvm/*/node.exe",
            "AppData/Roaming/npm/node.exe",
            ".workbuddy/binaries/node/versions/*/node.exe",
            "AppData/Local/fnm_multishells/*/node.exe",
        ]
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
            if base:
                candidates.append(str(Path(base) / "nodejs/node.exe"))
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(str(Path(local) / "Programs/nodejs/node.exe"))
            candidates.append(str(Path(local) / "Volta/bin/node.exe"))
    else:
        candidates += ["/opt/homebrew/bin/node", "/usr/local/bin/node", "/usr/bin/node"]
    for pattern in patterns:
        try:
            candidates += sorted(glob.glob(str(HOME / pattern)), reverse=True)
        except OSError:
            pass
    return _first_executable(candidates)


def curl_exe():
    if IS_WINDOWS:
        builtin = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
        if builtin.is_file():
            return str(builtin)
    return shutil.which("curl") or "curl"


def mixed_port(default=7897):
    """从 Clash Verge config.yaml 读取 mixed-port，读不到时回退默认值。"""
    cfg = verge_dir() / "config.yaml"
    try:
        for raw in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
            if not raw or raw[0].isspace():
                continue
            key, sep, value = raw.partition(":")
            if sep and key.strip() == "mixed-port":
                port = int(value.strip().strip('"').strip("'"))
                if 0 < port < 65536:
                    return port
    except (OSError, ValueError):
        pass
    return default


def _mihomo_candidates():
    candidates = [os.environ.get("CLASH_GUARD_MIHOMO")]
    try:
        required = json.loads(
            (WORK / "clash-guard-required-config.json").read_text(encoding="utf-8"))
        candidates.append(required.get("mihomo_path"))
    except Exception:
        pass
    if IS_WINDOWS:
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                     os.path.join(os.environ.get("LOCALAPPDATA") or "", "Programs"),
                     os.environ.get("LOCALAPPDATA")):
            if not base:
                continue
            for folder in ("Clash Verge", "Clash Verge Rev", "clash-verge-rev"):
                for exe in ("verge-mihomo.exe", "verge-mihomo-alpha.exe"):
                    candidates.append(str(Path(base) / folder / exe))
        candidates += [shutil.which("verge-mihomo"), shutil.which("verge-mihomo.exe"),
                       shutil.which("mihomo"), shutil.which("mihomo.exe")]
    elif IS_MAC:
        candidates += [
            "/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo",
            "/Applications/Clash Verge Rev.app/Contents/MacOS/verge-mihomo",
            "/opt/homebrew/bin/mihomo",
            "/usr/local/bin/mihomo",
        ]
    else:
        candidates += [shutil.which("verge-mihomo"), shutil.which("mihomo"),
                       "/usr/bin/verge-mihomo"]
    return [item for item in candidates if item]


def mihomo_bin():
    for item in _mihomo_candidates():
        if Path(str(item)).is_file():
            return str(item)
    raise RuntimeError(MIHOMO_MISSING)


def pythonw_exe():
    """Windows 计划任务用 pythonw 后台运行，避免弹出控制台窗口。"""
    exe = Path(sys.executable)
    if IS_WINDOWS:
        candidate = exe.with_name("pythonw.exe")
        if candidate.is_file():
            return str(candidate)
    return str(exe)


@contextlib.contextmanager
def locked(path, blocking=False):
    """跨平台文件互斥锁；blocking=False 且已被占用时抛出 BlockingIOError。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    try:
        if IS_WINDOWS:
            import msvcrt
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
            try:
                msvcrt.locking(handle.fileno(), mode, 1)
            except OSError as exc:
                raise BlockingIOError(str(exc)) from exc
        else:
            import fcntl
            flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
            fcntl.flock(handle, flags)
        try:
            yield handle
        finally:
            if IS_WINDOWS:
                import msvcrt
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
    finally:
        handle.close()


def stop_process_tree(proc, grace=8):
    """终止进程及其子进程，等待退出；超时升级为强杀。"""
    if proc is None:
        return
    if proc.poll() is None:
        if IS_WINDOWS:
            try:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=15)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            if IS_WINDOWS:
                try:
                    proc.kill()
                except Exception:
                    pass
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
        return
    # 进程已退出，但可能仍留有子进程（例如 curl）；尽力清理进程组/树
    if not IS_WINDOWS:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass
