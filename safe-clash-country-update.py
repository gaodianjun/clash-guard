#!/usr/bin/env python3
"""Clash 订阅与国家组的事务式安全更新入口。

2026-11-10 重构：探测阶段使用「隔离实例」，主运行配置全程不动。
  1. 备份现有配置与远程订阅；
  2. 直连下载新订阅（与 Clash Verge 客户端一致，避免拿到不同批次）；
  3. 用现有运行配置为骨架 + 新订阅的节点/组/规则，生成候选配置并做内核校验；
  4. 在独立端口 17898 的隔离 mihomo 实例里加载候选配置，滚动探测真实出口国家；
     此时 clash-verge.yaml 与用户正在使用的链路完全没有变化；
  5. 只要出现任意国家的合格节点，才停止隔离实例、生成最终配置并一次性切换；
  6. 任何环节失败都保留原配置，回滚已下载的新订阅。

「🚦 智能出口」保证美国节点全挂时自动落到其他可用节点，不会断网；
用户手动选中的策略组或具体节点一律保留，脚本不覆盖。
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import clash_guard_api as capi
import clash_guard_compat as compat
from clash_guard_profile import active_profile

W = Path(__file__).resolve().parent
D = compat.verge_dir()
PROFILES = D / "profiles.yaml"
RUNTIME = D / "clash-verge.yaml"
REMOTE, JS, SUBSCRIPTION_URL = active_profile()
COUNTRIES = W / "country-groups.json"
NODE_ID = W / "node-identity.py"
POOL = W / "node-pool.json"
PRUNED = compat.STATE / "pruned-nodes.json"
PROBE = W / "probe-nodes-rolling.py"
REFRESH = W / "refresh-country-groups.py"
APPLY = W / "apply-clash-optimization.rb"
LOCK = W / ".safe-country-update.lock"
STATE = W / ".subscription-trigger-state.json"
SELECTORS = ["🚀 节点选择", "🐟 漏网之鱼", "☁️ CloudFlareCDN"]
SMART_GROUP = "🚦 智能出口"

STAGING = W / "state/maintenance"
MERGED = STAGING / "clash-subscription-merged.yaml"
MERGE_PLAN = STAGING / "clash-node-merge-plan.json"
KEEP_SELECTION = STAGING / "clash-keep-selection.json"
CANDIDATE = STAGING / "clash-subscription-candidate.yaml"
INSTANCE = STAGING / "clash-probe-instance.yaml"
PROBE_SOCK = compat.TMP / "wb-clash-probe.sock"
PROBE_PORT = 17898
PROXY_FOR_PROBE = f"http://127.0.0.1:{PROBE_PORT}"
PROBE_WORKDIR = compat.TMP / "wb-mihomo-dir"
# 隔离内核必须用不同的可执行文件名启动。Clash Verge 客户端启动时会检测
# 「已有 verge-mihomo 进程」并拒绝启动内核，原名隔离实例会直接把重启卡死。
# Windows 下必须以 .exe 结尾才能被系统加载。
PROBE_BIN = compat.TMP / ("clashguard-probe.exe" if compat.IS_WINDOWS else "clashguard-probe")
# 隔离实例的控制器地址：macOS 用 Unix socket，Windows 用独占的本地 TCP 端口。
PROBE_API_PORT = 17899
PROBE_TARGET = (("tcp", f"127.0.0.1:{PROBE_API_PORT}", secrets.token_urlsafe(32)) if compat.IS_WINDOWS
                else ("unix", str(PROBE_SOCK), ""))
PROBE_API_ENV = (f"tcp:127.0.0.1:{PROBE_API_PORT}" if compat.IS_WINDOWS
                 else f"unix:{PROBE_SOCK}")


class Deferred(RuntimeError):
    """主内核不在线或客户端刚重建配置：本轮不提交，保留触发稍后重试。"""

# 把合并计划写回 YAML 骨架：proxies 用计划结果，组/规则用新订阅，
# 并把所有实体节点名注入三个 selector 候选（否则别名节点无法被探测/手动选中）。
RUBY_MERGE = r'''
require "yaml"; require "json"
base = YAML.load_file(ARGV[0]); sub = YAML.load_file(ARGV[1])
plan = JSON.parse(File.read(ARGV[2]))
%w[proxy-groups rules].each { |k| base[k] = sub[k] if sub[k] }
base["proxies"] = plan["proxies"]
names = plan["proxies"].map { |p| p["name"] }
(base["proxy-groups"] || []).each do |g|
  next unless g["type"] == "select" && plan["selector_names"].include?(g["name"])
  g["proxies"] = ((g["proxies"] || []) + names).uniq
end
File.write(ARGV[3], base.to_yaml)
'''


def sh(args, check=True, capture=False):
    return subprocess.run(args, check=check, text=True, encoding="utf-8",
                          errors="replace", capture_output=capture)


def api(method, path, body=None):
    out = capi.text(method, path, body, timeout=15)
    return json.loads(out) if out.strip() else None


def set_selector(name, value):
    capi.set_selector(name, value, timeout=15)


# 事务开始前快照放在固定槽位、覆盖写：反复维护/重启不会产生新目录，
# 磁盘占用恒定，也完全不需要「删除」这个动作。
# 2026-11-12 教训：曾改为「每轮新建带时间戳的目录 + 事后批量清理旧目录」，
# 批量删除在受限执行环境里会被安全策略直接拦截，把整笔维护事务打断在备份
# 阶段。任何清理逻辑都不允许出现在事务关键路径上。
BACKUP_DIR = D / "backup-safe-current"


def backup():
    """保存事务开始前的全部生产文件快照，返回可交给 restore() 的目录。"""
    BACKUP_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    BACKUP_DIR.chmod(0o700)
    for path in [RUNTIME, PROFILES, REMOTE, JS, COUNTRIES, POOL, PRUNED]:
        if path.exists():
            shutil.copy2(path, BACKUP_DIR / path.name)
        else:
            (BACKUP_DIR / path.name).unlink(missing_ok=True)
    return BACKUP_DIR


def kernel_online():
    """主内核必须在线才允许启动/提交完整维护。

    2026-11-11 事故：用户点「更新订阅」后立刻重启客户端，主内核已退出，
    但事务仍启动了隔离 mihomo 并跑了 3 分钟探测。客户端把该隔离进程误判为
    「已有内核进程正在运行」，拒绝启动内核；事务最终也因无主 API 可重载而失败。
    """
    return capi.version_ok(timeout=3)


def restore(directory):
    """恢复文件；内核重载失败不能让回滚逻辑异常逃逸。"""
    mapping = {
        "clash-verge.yaml": RUNTIME,
        "profiles.yaml": PROFILES,
        REMOTE.name: REMOTE,
        JS.name: JS,
        COUNTRIES.name: COUNTRIES,
        POOL.name: POOL,
        PRUNED.name: PRUNED,
    }
    for name, target in mapping.items():
        source = directory / name
        if source.exists():
            shutil.copy2(source, target)
        else:
            target.unlink(missing_ok=True)
    try:
        reload_runtime()
        return True
    except Exception as exc:
        # 主内核重启/离线时文件已恢复即可；下次启动会读取磁盘，不需要向调用方抛错。
        print("回滚重载未完成（文件已恢复，内核未在线）: %s" % exc, file=sys.stderr)
        return False


def reload_runtime():
    capi.reload_config(RUNTIME, timeout=20)


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def stabilize_subscription(before, runtime_at_start, step=12, rounds=4):
    """等待订阅与运行配置稳定，并在客户端完成写入后刷新基线。

    2026-11-11 22:07 实测：Clash Verge 点「更新订阅」时，WatchPaths 在订阅
    文件第一次写入就唤起守护，但客户端直到 17 秒后才完成下载并重建运行配置。
    旧逻辑立即启动隔离探测，跑满 10 分钟、54 个候选三轮探测后，才在提交前
    发现运行配置变了，整轮结果全部丢弃并返回 75。这里在启动昂贵探测之前先
    等待并刷新基线，使本轮直接基于最终订阅成功提交，避免数百次无用请求。
    """
    for i in range(rounds):
        time.sleep(step)
        remote_now = file_hash(REMOTE)
        runtime_now = file_hash(RUNTIME)
        if remote_now == before and runtime_now == runtime_at_start:
            return before, runtime_at_start
        print("订阅/运行配置仍在写入，刷新基线 (%d/%d)" % (i + 1, rounds), flush=True)
        before, runtime_at_start = remote_now, runtime_now
    raise Deferred("订阅与运行配置持续写入，延后到下一轮")


def run_probe_with_watchdog(before, runtime_at_start, interval=5):
    """滚动探测期间持续监视订阅/运行配置；一旦再次变化立即终止探测。

    长事务中用户可能又点一次更新订阅或重启客户端。继续探测旧订阅毫无意义，
    尽早结束可避免白跑剩余轮次；终止整个进程组，防止残留 curl 子进程。
    """
    proc = subprocess.Popen(
        [sys.executable, str(PROBE), "--plan", str(MERGE_PLAN)], stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        start_new_session=not compat.IS_WINDOWS,
        env={**os.environ, "CLASH_API_TARGET": PROBE_API_ENV,
             "CLASH_API_SECRET": PROBE_TARGET[2], "CLASH_PROXY": PROXY_FOR_PROBE,
             "CLASH_CFG": str(INSTANCE), "PYTHONIOENCODING": "utf-8"})

    def drain():
        for line in proc.stdout:
            print(line, end="", flush=True)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()

    def abort(reason):
        print("探测中止并延后: " + reason, flush=True)
        compat.stop_process_tree(proc, grace=10)
        raise Deferred(reason)

    ticks = 0
    while proc.poll() is None:
        time.sleep(interval)
        ticks += 1
        if file_hash(REMOTE) != before or file_hash(RUNTIME) != runtime_at_start:
            abort("探测期间订阅或运行配置再次变化")
        # 用户可能在探测中途退出/重启客户端。主内核一消失，本轮结果既无处
        # 提交也无 API 可热重载，继续跑满剩余轮次只是白费请求，还可能干扰
        # 客户端重启。本地 unix socket 检查每 15 秒一次，不产生外部流量。
        if ticks % 3 == 0 and not kernel_online():
            abort("探测期间主内核已离线（客户端重启）")
    reader.join(timeout=5)
    if proc.returncode != 0:
        raise RuntimeError("滚动探测失败，返回码 %d" % proc.returncode)


def current_selection_nodes():
    """当前三个 selector 手动选中的具体节点名（组名忽略）。

    这些实体即使没进节点池也要保留原名，避免订阅更新后用户手动钉的链路
    被换成同名但不同 IP/端口的另一个实体。
    """
    try:
        proxies = api("GET", "/proxies")["proxies"]
    except Exception as exc:
        # 客户端正在退出/重启时主内核会短暂不可达。这是「时机不对」而非配置
        # 问题，不能按维护失败进入 30 分钟长冷却（2026-11-12 实测：用户点更新
        # 订阅后立刻退出重启，事务被误判失败，随后的新订阅被晾了半小时）。
        if not kernel_online():
            raise Deferred("读取入口选择时主内核已离线") from exc
        raise RuntimeError(
            "无法读取当前入口选择，拒绝在可能丢失手动选择的情况下合并订阅") from exc
    group_types = {"Selector", "Fallback", "URLTest", "Relay", "LoadBalance",
                   "Direct", "Reject", "RejectDrop", "Compatible", "Pass"}
    names = []
    for selector in SELECTORS:
        now = (proxies.get(selector) or {}).get("now")
        info = proxies.get(now) or {}
        if now and info.get("type") not in group_types and now not in names:
            names.append(now)
    return names


def verify_country_groups(previous_choices, samples=5):
    """校验热重载后的国家测速组，恢复仍可选的手动入口。"""
    proxies = api("GET", "/proxies")["proxies"]
    country_data = json.loads((W / "country-groups.json").read_text(encoding="utf-8"))
    countries = {}
    for spec in country_data["groups"]:
        name = spec["name"]
        group = proxies.get(name)
        if not group:
            continue
        members = group.get("all") or []
        if (group.get("type") != "URLTest" or not members
                or any(member not in proxies for member in members)):
            raise RuntimeError("国家测速组无效: " + name)
        countries[name] = len(members)
    if not countries or SMART_GROUP not in proxies:
        raise RuntimeError("国家测速组或智能出口未加载")

    smart = proxies[SMART_GROUP]
    choices = smart.get("all") or []
    global_group = "🌐 全局兜底"
    default = next((g['name'] for g in country_data['groups']
                    if g.get('loc') == 'US' and g['name'] in countries), global_group)
    if (smart.get("type") != "Selector" or not choices or choices[0] != default or global_group not in choices
            or not set(countries).issubset(choices)):
        raise RuntimeError("智能出口未包含全局自动与已识别的地区优选组")
    previous = previous_choices.get(SMART_GROUP)
    target = previous if previous in choices else default
    if smart.get("now") != target:
        set_selector(SMART_GROUP, target)
    selections = {SMART_GROUP: target}
    for selector in SELECTORS:
        entry = proxies.get(selector) or {}
        choices = entry.get("all") or []
        if SMART_GROUP not in choices:
            raise RuntimeError("入口缺少智能出口: " + selector)
        previous = previous_choices.get(selector)
        target = previous if previous in choices else SMART_GROUP
        if entry.get("now") != target:
            set_selector(selector, target)
        selections[selector] = target
    values = []
    for _ in range(samples):
        url = "https://www.cloudflare.com/cdn-cgi/trace?t=" + str(time.time_ns())
        result = subprocess.run([compat.curl_exe(), "--silent", "--max-time", "12", "-x",
                                 f"http://127.0.0.1:{compat.mixed_port()}", "-H",
                                 "Connection: close", url],
                                capture_output=True, text=True, encoding="utf-8",
                                errors="replace")
        trace = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        values.append((trace.get("loc"), trace.get("colo")))
    return countries, values, selections


def mark_state(success=False, verified_hash=None):
    """记录订阅哈希；success=True 时额外记下「本日已成功刷新」时间戳。

    只登记「本轮事务真正验证并提交」的那一份订阅指纹。若提交前后用户又点
    了更新订阅，新指纹与 verified_hash 不同，触发条件自然保留给下一轮，
    绝不能用当下 digest() 把没验证过的新订阅提前消费掉。
    """
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    data["at"] = time.time()
    if success:
        data["hash"] = verified_hash or file_hash(REMOTE)
        data["last_success_at"] = time.time()
    # 失败时不更新 hash：否则即使 worker 被中断，订阅变化触发也会被永久消费。
    STATE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def update_remote_subscription():
    url = SUBSCRIPTION_URL
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise RuntimeError("订阅没有有效的 HTTP(S) 地址")
    temp = REMOTE.with_suffix(".yaml.candidate")
    # 直连下载：Clash Verge 客户端也是直连更新订阅，保持同一批次类型
    result = subprocess.run([
        compat.curl_exe(), "--fail", "--location", "--silent", "--show-error",
        "--connect-timeout", "20", "--max-time", "150",
        "--speed-limit", "1024", "--speed-time", "45",
        "--noproxy", "*", "--retry", "1", "-o", str(temp), url
    ], capture_output=True, text=True, encoding="utf-8", errors="replace")

    # 订阅服务端慢/超时不该让整个维护事务回滚：维护的核心是「重测节点 +
    # 重建国家组」，用现有订阅一样能完成，且旧订阅里的实体都经过实测。
    # 只有连可用旧订阅都没有时才真正失败。
    def fallback(reason):
        temp.unlink(missing_ok=True)
        if REMOTE.exists() and REMOTE.stat().st_size > 1000:
            print("订阅更新失败，沿用现有订阅继续维护: " + reason, file=sys.stderr)
            return False
        raise RuntimeError("订阅更新失败且无可用旧订阅: " + reason)

    if result.returncode != 0:
        return fallback(result.stderr.strip())
    body = temp.read_text(encoding="utf-8", errors="replace")
    if "proxies:" not in body or "proxy-groups:" not in body or len(body) < 1000:
        return fallback("订阅候选内容不完整")
    shutil.move(str(temp), str(REMOTE))
    print("订阅候选校验通过并写入:", REMOTE)
    return True


def build_candidate():
    """以现有运行配置为骨架，合并「旧可用实体 + 新订阅实体」生成候选配置。

    不再全量替换 proxies：node-identity.py 按实际链路指纹判重，旧可用节点
    保留原名（用户手动选中的名字不会指向另一个实体），新订阅里同指纹的复用
    旧实体，同名不同实体的改别名，全部一起进入隔离实例重新验证。
    """
    STAGING.mkdir(mode=0o700, parents=True, exist_ok=True)
    KEEP_SELECTION.write_text(
        json.dumps(current_selection_nodes(), ensure_ascii=False), encoding="utf-8")
    sh([sys.executable, str(NODE_ID), "plan",
        "--runtime", str(RUNTIME), "--subscription", str(REMOTE),
        "--keep-names", str(KEEP_SELECTION), "--out", str(MERGE_PLAN)])
    sh(compat.ruby_cmd("-e", RUBY_MERGE, str(RUNTIME), str(REMOTE),
                       str(MERGE_PLAN), str(MERGED)))
    subprocess.run(compat.ruby_cmd(str(APPLY), str(MERGED), str(CANDIDATE)), check=True,
                   env={**os.environ, "CLASH_GUARD_PROBE": "1"})
    check = sh([compat.mihomo_bin(), "-t", "-f", str(CANDIDATE), "-d", str(D)],
               check=False, capture=True)
    output = (check.stdout or "") + (check.stderr or "")
    if check.returncode != 0 or "successful" not in output.lower():
        raise RuntimeError("新订阅候选配置内核校验失败: " + output[-800:])
    print("候选配置已通过内核校验（主运行配置未改动）")
    return CANDIDATE


def ensure_probe_binary():
    """把内核二进制复制成不含 mihomo/clash 字样的一次性副本，避免被客户端误判。"""
    source = Path(compat.mihomo_bin())
    src_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    if PROBE_BIN.is_file():
        try:
            if hashlib.sha256(PROBE_BIN.read_bytes()).hexdigest() == src_hash:
                return
        except OSError:
            pass
    shutil.copy2(source, PROBE_BIN)
    if compat.IS_MAC:
        os.chmod(PROBE_BIN, 0o755)
        subprocess.run(["/usr/bin/xattr", "-c", str(PROBE_BIN)],
                       check=False, capture_output=True)
    elif not compat.IS_WINDOWS:
        os.chmod(PROBE_BIN, 0o755)
    if not PROBE_BIN.is_file() or (not compat.IS_WINDOWS and not os.access(PROBE_BIN, os.X_OK)):
        raise RuntimeError("隔离内核副本不可用")


def cleanup_stale_probe_instance():
    """清理上一轮事务被强杀（关机 / 断电）遗留的隔离内核。

    残留实例会占住 17898 端口和控制器，导致下一轮事务启动失败，甚至
    误连到上一轮的旧配置。只精确匹配隔离副本自己的镜像名/路径。
    """
    if compat.IS_WINDOWS:
        result = subprocess.run(
            ["taskkill", "/F", "/IM", PROBE_BIN.name],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        if result.returncode == 0:
            print("已清理残留隔离实例: %s" % PROBE_BIN.name, file=sys.stderr)
            time.sleep(1)
        return
    pattern = "^" + re.escape(str(PROBE_BIN))
    try:
        out = subprocess.check_output(["pgrep", "-f", pattern], text=True,
                                      stderr=subprocess.DEVNULL, timeout=5)
        pids = [int(x) for x in out.split()
                if x.isdigit() and int(x) != os.getpid()]
    except Exception:
        pids = []
    for pid in pids:
        try:
            os.kill(pid, 15)
        except Exception:
            pass
    if pids:
        time.sleep(1)
        for pid in pids:
            try:
                os.kill(pid, 9)
            except Exception:
                pass
        print("已清理残留隔离实例: %s" % pids, file=sys.stderr)
    PROBE_SOCK.unlink(missing_ok=True)


def start_probe_instance(candidate):
    """在独立端口启动隔离内核，仅改端口/控制器/日志，避免端口冲突。"""
    cleanup_stale_probe_instance()
    common = (
        'c["mixed-port"]=17898; c["log-level"]="warning";'
        'c["allow-lan"]=false; c["bind-address"]="127.0.0.1";'
        'c["tun"]||={}; c["tun"]["enable"]=false;'
        'File.write(ARGV[1], c.to_yaml)'
    )
    if compat.IS_WINDOWS:
        ruby = (
            'require "yaml"; c=YAML.load_file(ARGV[0]);'
            'c.delete("external-controller-unix");'
            'c.delete("external-controller-pipe");'
            f'c["external-controller"]="127.0.0.1:{PROBE_API_PORT}";'
            'c["secret"]=ENV.fetch("PROBE_INSTANCE_SECRET");' + common
        )
        ruby_args = [str(candidate), str(INSTANCE)]
    else:
        ruby = (
            'require "yaml"; c=YAML.load_file(ARGV[0]);'
            'c["external-controller-unix"]=ARGV[2];'
            'c["external-controller"]="";'
            'c.delete("secret");' + common
        )
        ruby_args = [str(candidate), str(INSTANCE), str(PROBE_SOCK)]
    PROBE_WORKDIR.mkdir(parents=True, exist_ok=True)
    # 隔离实例必须自带 geo 数据，否则会卡在下载 GeoSite.dat，控制器一直不就绪
    for pattern in ("*.dat", "*.mmdb"):
        for src in D.glob(pattern):
            shutil.copy2(src, PROBE_WORKDIR / src.name)
    subprocess.run(compat.ruby_cmd("-e", ruby, *ruby_args), check=True,
                   env={**os.environ, "PROBE_INSTANCE_SECRET": PROBE_TARGET[2]})
    ensure_probe_binary()
    if not compat.IS_WINDOWS:
        PROBE_SOCK.unlink(missing_ok=True)
    proc = subprocess.Popen(
        [str(PROBE_BIN), "-f", str(INSTANCE), "-d", str(PROBE_WORKDIR)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        cwd=str(PROBE_WORKDIR))
    for _ in range(60):
        if capi.version_ok(timeout=2, target_spec=PROBE_TARGET):
            break
        if proc.poll() is not None:
            raise RuntimeError("隔离探测实例启动失败（内核已退出）")
        time.sleep(0.5)
    else:
        stop_probe_instance(proc)
        raise RuntimeError("隔离探测实例控制器未就绪")
    time.sleep(2)
    print(f"隔离探测实例已启动（127.0.0.1:{PROBE_PORT}），主链路保持不动")
    return proc


def stop_probe_instance(proc):
    if proc is None:
        return
    # 探测内核继承事务进程组。只关闭这个子进程，不能对共享进程组发信号。
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    if not compat.IS_WINDOWS:
        PROBE_SOCK.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=["schedule", "manual", "test"], default="test")
    parser.add_argument("--subscription-already-updated", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    try:
        with compat.locked(LOCK, blocking=False) as lock:
            return run_transaction(args)
    except BlockingIOError:
        print("已有安全更新任务运行，本次保留触发并稍后重试")
        return 75


def run_transaction(args):
    # 主内核不在线时绝不启动隔离实例：客户端会把它误判为「已有内核进程」，
    # 导致用户重启后内核起不来（2026-11-11 实测）。保留触发，等上线后补跑。
    if not kernel_online():
        print("主内核未在线，本次维护延后（不启动隔离实例、不改动任何配置）")
        return 75

    before = file_hash(REMOTE)
    runtime_at_start = file_hash(RUNTIME)
    # 客户端可能还没写完订阅/重建配置；先稳定化再备份，保证备份与候选
    # 都基于同一份最终文件，也避免拿旧订阅白跑一整轮探测。
    try:
        before, runtime_at_start = stabilize_subscription(before, runtime_at_start)
    except Deferred as exc:
        # 尚未备份、尚未写任何生产文件，直接延后即可。
        print("维护延后（触发条件保留）:", exc, file=sys.stderr)
        return 75
    saved = backup()
    print("备份:", saved)
    probe_proc = None
    candidate = None
    try:
        try:
            if args.source == "schedule" and not args.subscription_already_updated:
                if update_remote_subscription():
                    # 本轮自己下载了新订阅：必须刷新基线，否则提交前
                    # 「订阅在维护期间再次更新」复核必然命中，周期维护
                    # 会永远停在延后状态（2026-11-12 代码走查发现）。
                    before, runtime_at_start = stabilize_subscription(
                        file_hash(REMOTE), file_hash(RUNTIME))
            if args.source == "manual" and before == "":
                raise RuntimeError("远程订阅文件不存在")
            candidate = build_candidate()
            probe_proc = start_probe_instance(candidate)

            run_probe_with_watchdog(before, runtime_at_start)
            result = json.loads((W / "node-country-map.json").read_text(encoding="utf-8"))
            groups = {g["group"]: len(g["nodes"]) for g in result.get("groups", [])
                      if g.get("nodes")}
            if not groups:
                raise RuntimeError("没有合格的国家组节点")
            if args.dry_run:
                print("DRY RUN：国家组候选", groups)
                # 演练不得消费订阅事件或留下新 REMOTE/JS/国家组状态。
                stop_probe_instance(probe_proc)
                probe_proc = None
                restore(saved)
                print("DRY RUN：已恢复演练前全部生产文件，未更新订阅指纹")
                return 0

            # 提交前复核：长探测期间用户可能重启了客户端，或内核临时退出。
            # 此时不能用旧骨架覆盖客户端刚重建的运行配置，也不能在没有主 API
            # 的情况下热重载；直接延后并保留订阅触发。
            if not kernel_online():
                raise Deferred("提交前主内核已离线")
            if file_hash(REMOTE) != before:
                raise Deferred("订阅在维护期间再次更新")
            if file_hash(RUNTIME) != runtime_at_start:
                raise Deferred("客户端在维护期间重建了运行配置")

            # 提交前先关闭隔离实例，避免端口/socket 冲突
            stop_probe_instance(probe_proc)
            probe_proc = None
            cmd = [sys.executable, str(REFRESH), "--apply"]
            if candidate:
                cmd += ["--from", str(candidate)]
            refresh_env = os.environ.copy()
            refresh_env["CLASH_REFRESH_PARENT_LOCK_HELD"] = "1"
            previous_choices = {name: (item or {}).get("now")
                                for name, item in api("GET", "/proxies")["proxies"].items()
                                if name in SELECTORS or (name == SMART_GROUP and item.get("type") == "Selector")}
            subprocess.run(cmd, check=True, text=True, encoding="utf-8",
                           errors="replace", env=refresh_env)
            countries, traces, selections = verify_country_groups(previous_choices)
            valid_samples = sum(1 for loc, _ in traces if loc)
            # 代理端口未就绪 / 本机网络抖动时 5 次采样可能全是空结果。
            # 这时即便用户有手动选择（strict=False），也不能把「完全没验证」
            # 当成提交成功。
            if valid_samples < 3:
                raise RuntimeError("提交后出口采样仅 %d/%d 有效，回滚" %
                                   (valid_samples, len(traces)))
            # 节点池和软删除生命周期也是事务提交的一部分；全部成功后才能记录成功时间。
            pool_result = subprocess.run(
                [sys.executable, str(NODE_ID), "update-pool",
                 "--config", str(RUNTIME), "--map", str(W / "node-country-map.json"),
                 "--source-config", str(candidate)],
                capture_output=True, text=True, encoding="utf-8", errors="replace")
            if pool_result.returncode != 0:
                detail = ((pool_result.stdout or "") + (pool_result.stderr or "")).strip()
                raise RuntimeError("节点池/软删除生命周期更新失败，整笔维护回滚: " + detail[-1200:])
            print(pool_result.stdout.strip())
            mark_state(success=True, verified_hash=before)
            print("提交成功，国家测速组:", countries)
            print("入口选择(尊重手动):", selections)
            print(f"出口采样: {traces}")
            return 0
        finally:
            stop_probe_instance(probe_proc)
    except Deferred as exc:
        # 提交阶段之前延后：manual/补跑未写生产文件；schedule 若已下载新
        # 订阅则恢复备份，避免留下半更新状态。触发条件一律保留等待重试。
        if args.source == "schedule" and not args.subscription_already_updated:
            try:
                restore(saved)
                print("已恢复本轮下载的订阅:", saved, file=sys.stderr)
            except Exception as rollback_exc:
                print("延后回滚未完成，需人工检查: %s" % rollback_exc,
                      file=sys.stderr)
        print("维护延后（触发条件保留）:", exc, file=sys.stderr)
        return 75
    except Exception as exc:
        # 主内核在事务中途退出（用户点了更新订阅后立刻退出/重启客户端）时，
        # 所有 API 类失败都只是「时机不对」，不是配置或探测结论有问题。按延后
        # 处理并保留订阅触发，避免 30 分钟长冷却把随后到来的新订阅晾在那儿。
        kernel_gone = not kernel_online()
        label = ("维护延后（主内核已离线，触发条件保留）" if kernel_gone
                 else "失败，开始回滚")
        print("%s: %s" % (label, exc), file=sys.stderr)
        restored = False
        try:
            restored = restore(saved)
            print("已恢复备份:", saved, file=sys.stderr)
        except Exception as rollback_exc:
            # 兜底：绝不让回滚自身异常覆盖原始失败，也绝不冒充回滚成功。
            print("回滚未完成，需人工检查: %s" % rollback_exc, file=sys.stderr)
        if not restored and not kernel_gone:
            print("警告：内核在线但回滚重载失败，运行配置可能与磁盘不一致",
                  file=sys.stderr)
        if kernel_gone:
            return 75
        mark_state()
        return 1


if __name__ == "__main__":
    compat.setup_console()
    raise SystemExit(main())
