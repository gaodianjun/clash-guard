#!/usr/bin/env python3
"""Clash 守护定时 · 一次性 worker（系统级 LaunchAgent 按需唤起，无常驻进程）。

生命周期由 macOS launchd 管理，业务生命周期由 Clash 内核决定：
  * Clash 内核没在跑  -> 立即退出，不碰任何配置、不联网、不产生常驻进程；
  * Clash 内核在跑    -> 检查订阅变化 / 周期性重测 / 失败重试，干完就退出；
  * Clash 退出        -> 下一轮 worker 立即退出，定时实际停止工作。

负责三类触发：
  1. 手动在 Clash Verge 里点「更新订阅」：订阅文件 hash 变化 -> 防抖 5s -> 事务式重测国家组；
     （客户端自动更新保持关闭：它会先重载原始订阅、冲掉自建组，造成非美国出口空窗）
  2. 每 7 天一次的周期性完整重测：12:30 之后首次 Clash 在线时直连下载订阅 + 安全维护；
     节点可用性平时由 mihomo 内建 url-test/fallback 健康检查实时兜底，无需额外进程。
  3. 事务失败：保留触发条件并冷却 30 分钟，由 10 分钟兜底自动重试。

所有实际改动都走 safe-clash-country-update.py 的事务（备份 -> 隔离实例滚动探测
-> 校验 -> 提交/回滚），并且不会覆盖用户手动选中的节点或策略组。
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

W = Path(__file__).resolve().parent
HOME = Path.home()
D = HOME / "Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"
CFG = D / "config.yaml"
REMOTE = D / "profiles/YOUR_PROFILE_UID.yaml"
RUNNER = W / "safe-clash-country-update.py"
MAIN_STATE = W / ".subscription-trigger-state.json"

GUARD_DIR = HOME / ".local/share/clash-guard-state"
WORKER_STATE = GUARD_DIR / "worker-state.json"
STATUS = GUARD_DIR / "status.json"
LOG = GUARD_DIR / "guard.log"
STD_OUT_LOG = GUARD_DIR / "guard.out.log"   # launchd StandardOutPath
STD_ERR_LOG = GUARD_DIR / "guard.err.log"   # launchd StandardErrorPath
LOCK = GUARD_DIR / "worker.lock"
FORCE_FILE = GUARD_DIR / "force-maintain"

# 日志硬上限：三个文件配额之和 = 1,000,000 字节（十进制 1 MB）。
# 不做 .log.1 轮转——那会额外产生一个近 1MB 的副本，直接突破上限。
# 状态文件（status.json / worker-state.json）是覆盖写、固定几百字节，不属日志。
LOG_BUDGET = 1_000_000
LOG_CAPS = (
    (LOG, 580_000),
    (STD_OUT_LOG, 210_000),
    (STD_ERR_LOG, 210_000),
)

LABEL = "com.clashguard.agent"
TICK = 30                # 仅 --loop 调试模式使用；生产为一次性唤起，无常驻
# 事件收敛：短时间连点「更新订阅」/反复重启时，不排队、不逐个处理中间版本，
# 只等最后一份订阅连续 QUIET_WINDOW 秒不再变化后跑一次事务。每轮 check 都会
# 重新比对订阅指纹，所以即使 WatchPaths 事件被 launchd 节流合并，10 分钟兜底
# 也一定发现待办，不存在「事件丢了没人管」的情况。
QUIET_WINDOW = 20
QUIET_TICK = 5
QUIET_MAX_WAIT = 180     # 连续乱点最多等 3 分钟，超时保留触发交给下一轮
DEFER_RETRY_MAX = 2      # 延后后在锁内自动补跑次数，避免干等 10 分钟兜底
DEFER_RETRY_DELAY = 20
DAILY_MINUTE = 12 * 60 + 30        # 日历唤起时刻：每天只做一次轻量判断，不必然跑事务
RETRY_GAP = 30 * 60               # 事务失败后至少 30 分钟再试
FULL_RESCAN_GAP = 7 * 24 * 3600   # 完整重测间隔（周）：池中已筛实体稳定，内核自带健康检查
# 服务端订阅数量可随时调整，事务超时必须按本轮候选规模自适应，不能写死。
# 单节点三轮探测最坏 3×10s，按每节点 60s 预算留足余量；42~67 节点仍走 90 分钟基准。
TRANSACTION_TIMEOUT_BASE = 90 * 60
TRANSACTION_TIMEOUT_PER_NODE = 60
TRANSACTION_TIMEOUT_MAX = 4 * 3600
POOL_CANDIDATE_SLOTS = 32        # 与 node-identity.py 的 POOL_LIMIT + QUARANTINE_LIMIT 对应


def now_iso():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _trim_to_tail(path, keep):
    """原地截断，只保留末尾 keep 字节：丢最老的、留最新的，便于排障。"""
    try:
        size = path.stat().st_size
        if size <= keep:
            return
        with path.open("rb") as handle:
            handle.seek(size - keep)
            data = handle.read()
        first_nl = data.find(b"\n")
        # 只丢正常的半行；若整段都是一行超长内容（如巨型 traceback），
        # 整体保留，否则会把 keep 字节几乎全丢光。
        if 0 <= first_nl < 4096:
            data = data[first_nl + 1:]
        path.write_bytes(data)            # 'wb' 原地截断，不新增文件
    except OSError:
        pass


def enforce_log_budget():
    """把所有日志文件的合计字节数压在 1 MB 以内；成本仅 3 次 stat + 1 次 glob。"""
    try:
        if not GUARD_DIR.exists():
            GUARD_DIR.mkdir(parents=True)
    except OSError:
        pass
    try:
        # 早期版本轮转出来的 guard.log.1 等副本一律清理，不再保留第二份
        for old in list(GUARD_DIR.glob("guard.log.*")):
            old.unlink(missing_ok=True)
        for path, cap in LOG_CAPS:
            if path.exists() and path.stat().st_size > cap:
                _trim_to_tail(path, cap // 2)
        # 兜底：launchd 以 append 持有 out/err，极端情况下可能重新膨胀
        total = sum(p.stat().st_size for p, _ in LOG_CAPS if p.exists())
        if total > LOG_BUDGET:
            for path, _ in LOG_CAPS:
                _trim_to_tail(path, 100_000)
    except OSError:
        pass


def log(message, quiet=False):
    """只写主日志一份。

    不再 print 到 stdout：launchd 会把 stdout 追加进 guard.out.log，
    等于每条日志写两遍且那份无上限。quiet 保留仅为兼容既有调用。
    """
    enforce_log_budget()
    line = "[%s] %s\n" % (now_iso(), message)
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(line)


def set_status(**fields):
    data = read_json(STATUS)
    data.update(fields)
    data["checked_at"] = now_iso()
    # 始终以当前登记为准：后台项改名后不能让状态文件停留在首次安装时的旧值。
    data["agent_label"] = LABEL
    data["note"] = "事件驱动(订阅变化) + 每7天完整重测(12:30后) + 10分钟兜底；一次性唤起，无常驻进程"
    write_json(STATUS, data)


def socket_path():
    for line in CFG.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("external-controller-unix:"):
            return line.split(":", 1)[1].strip()
    return ""


def clash_alive():
    """用 mihomo 控制 socket 判断内核是否真的活着（陈旧 socket 文件不算）。"""
    try:
        sock = socket_path()
        if not sock or not Path(sock).exists():
            return False
        out = subprocess.check_output(
            ["curl", "--silent", "--max-time", "3", "--unix-socket", sock,
             "-H", "Authorization: Bearer set-your-secret",
             "http://localhost/version"],
            text=True, stderr=subprocess.DEVNULL, timeout=6)
        return str(json.loads(out).get("version", "")).startswith("v")
    except Exception:
        return False


def digest():
    return hashlib.sha256(REMOTE.read_bytes()).hexdigest() if REMOTE.exists() else ""


def wait_for_quiet_subscription(current):
    """把短时间内的多次订阅写入合并成一次维护：只认最后稳定下来的那份。

    用户连点 N 次更新订阅、中间还夹着客户端重启时，中间版本全部无需维护——
    维护 8 分钟只应该针对最终订阅跑一次。这里在锁内轻量等待稳定（本地
    unix socket + 文件 hash，无外部请求），返回最终稳定的订阅指纹；
    持续变化超过上限或内核长时间不在线则返回 None，保留触发下轮自动收敛。
    """
    started = time.time()
    last_hash = current
    last_change = time.time()
    while True:
        time.sleep(QUIET_TICK)
        # 客户端退出/重启会重建配置并再次写入订阅，这段时间不能算「稳定」。
        if not clash_alive():
            last_change = time.time()
        else:
            now_hash = digest()
            if now_hash != last_hash:
                last_hash, last_change = now_hash, time.time()
        if not last_hash:
            return None
        if time.time() - last_change >= QUIET_WINDOW:
            return last_hash
        if time.time() - started >= QUIET_MAX_WAIT:
            # 内核已在线但用户仍在连续点击：不空等 10 分钟兜底，直接以最后
            # 一份订阅尝试维护。事务内的看门狗会在订阅再变时立即终止本轮，
            # 触发条件依旧保留，所以不会把中间版本当成最终结论。
            if not clash_alive():
                log("内核持续离线，暂不启动维护（触发已保留）")
                return None
            log("订阅在 %d 秒内持续变化，以最新一份尝试维护（触发仍保留）"
                % QUIET_MAX_WAIT)
            return last_hash


ENTRY_SELECTORS = ["🚀 节点选择", "🐟 漏网之鱼", "☁️ CloudFlareCDN"]
SMART_ENTRY = "🚦 智能出口"
GROUP_TYPES = {"Selector", "URLTest", "Fallback", "LoadBalance", "Relay"}


def ensure_entry():
    """修客户端重启把入口写回国家组的回退（21:43 实测）。

    Clash Verge 启动/退出时会用自己内存里的 selected 覆盖 profiles.yaml，
    光改文件没用。这里直接校正在运行内核里的选择，并同步写回文件。
    只纠正「非美国的自建组」；用户手动钉死的具体节点、♻️ 自动选择、
    🔯 故障转移，以及手动选的 🇺🇸 美国优选 一律尊重。
    """
    sock = socket_path()
    if not sock:
        return
    try:
        out = subprocess.check_output(
            ["curl", "--silent", "--max-time", "5", "--unix-socket", sock,
             "http://localhost/proxies"], text=True, timeout=8,
            stderr=subprocess.DEVNULL)
        data = json.loads(out).get("proxies", {})
    except Exception:
        return

    cg = read_json(W / "country-groups.json")
    default_group = cg.get("default_group", "🇺🇸 美国优选")
    self_groups = {g.get("name") for g in cg.get("groups", [])}
    bad = (self_groups - {default_group}) | {"🌐 全局兜底"}

    fixed = []
    fixed_selectors = []
    for selector in ENTRY_SELECTORS:
        cur = data.get(selector, {}).get("now")
        if cur not in bad or data.get(cur, {}).get("type") not in GROUP_TYPES:
            continue
        quoted = urllib.parse.quote(selector, safe="")
        body = json.dumps({"name": SMART_ENTRY}, ensure_ascii=False)
        try:
            res = subprocess.run(
                ["curl", "-s", "-m", "8", "-o", "/dev/null", "-w", "%{http_code}",
                 "--unix-socket", sock, "-X", "PUT",
                 "-H", "Content-Type: application/json", "-d", body,
                 "http://localhost/proxies/" + quoted],
                capture_output=True, text=True, timeout=12)
            if res.stdout.strip() in ("204", "200"):
                fixed.append("%s: %s -> %s" % (selector, cur, SMART_ENTRY))
                fixed_selectors.append(selector)
        except Exception:
            pass
    if not fixed:
        return

    pf = D / "profiles.yaml"
    try:
        text = pf.read_text(encoding="utf-8")
        for selector in fixed_selectors:
            text = re.sub(r"(- name: " + re.escape(selector) + r"\n\s+now: )[^\n]+",
                          lambda m: m.group(1) + SMART_ENTRY, text, count=1)
        pf.write_text(text, encoding="utf-8")
    except Exception as exc:
        log("入口持久化写入失败(内核已纠正): %s" % exc)
    log("入口守卫纠正客户端重启回退: " + " ; ".join(fixed))


def prune_dead_nodes():
    """常规空检查后自动清理持续 error 的节点。

    脚本自带：本机断网保护、连续 3 轮观测、组下限/当前选中节点保护、
    事务式备份-校验-热重载-回滚。正常状态不写任何日志，避免 10 分钟刷屏。
    """
    prune = W / "prune-dead-nodes.py"
    if not prune.exists():
        return
    try:
        result = subprocess.run([sys.executable, str(prune)], cwd=str(W),
                                capture_output=True, text=True, timeout=180)
        out = ((result.stdout or "") + (result.stderr or "")).strip()
        if not out:
            return
        if any(k in out for k in ("清理完成", "回滚", "失败", "断网", "超过阈值",
                                  "下限保护", "保护当前选中", "候选生成")):
            for line in out.splitlines()[-14:]:
                log("  | " + line, quiet=True)
    except Exception as exc:
        log("error 节点自动清理异常(配置未改动): %s" % exc)


def capacity_cap():
    """节点总数硬顶，读必需参数源；缺失/非法时与 node-identity.py 一致回退 50。"""
    try:
        cfg = json.loads((W / "clash-guard-required-config.json").read_text(
            encoding="utf-8"))
        value = (cfg.get("max_total_proxies")
                 or cfg.get("max_candidate_proxies")
                 or cfg.get("candidate_soft_cap"))
        if isinstance(value, int) and not isinstance(value, bool) and 10 <= value <= 300:
            return value
    except (OSError, ValueError, TypeError):
        pass
    return 50


def transaction_timeout():
    """按实际探测规模估算维护预算：订阅数由服务端控制，实体总数受硬顶封顶。

    服务端把订阅调到 200 个也不会白等 4 小时 —— 真正探测的最多 max_total_proxies 个。
    """
    try:
        out = subprocess.check_output(
            ["ruby", "-ryaml", "-e",
             'c=YAML.load_file(ARGV[0]); print((c["proxies"] || []).size)', str(REMOTE)],
            text=True, timeout=20, stderr=subprocess.DEVNULL)
        sub_count = max(0, int(out.strip()))
    except Exception:
        sub_count = 42       # 读不到订阅时沿用旧假设，不擅自放大预算
    estimate = min(sub_count + POOL_CANDIDATE_SLOTS, capacity_cap())
    return min(TRANSACTION_TIMEOUT_MAX,
               max(TRANSACTION_TIMEOUT_BASE, estimate * TRANSACTION_TIMEOUT_PER_NODE))


def run_transaction(source, already_updated=False):
    cmd = [sys.executable, str(RUNNER), "--source", source]
    if already_updated:
        cmd.append("--subscription-already-updated")
    timeout = transaction_timeout()
    log("启动事务: %s | 本轮预算 %d 分钟" % (" ".join(cmd[1:]), timeout // 60))
    proc = None
    try:
        proc = subprocess.Popen(cmd, cwd=str(W), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True,
                                start_new_session=True)
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            # 终止整个进程组，确保事务启动的隔离 mihomo 不会残留并占用 17898/socket。
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
            log("事务超时（%d 分钟），已终止整个隔离进程组" % (timeout // 60))
            return 1
        output = ((stdout or "") + (stderr or "")).strip()
        for line in output.splitlines()[-25:]:
            log("  | " + line, quiet=True)
        log("事务结束: 返回码 %d" % proc.returncode)
        return proc.returncode
    except Exception as exc:
        if proc and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except Exception:
                pass
        log("事务启动失败: %s" % exc)
        return 1


def check(alive=None):
    """返回 (退出码, 本轮是否存在未完成的维护待办)。

    run_once 需要区分「普通空检查」和「刚跑完事务 / 待办被冷却挂起」，否则
    会立刻再启动 prune 这个配置写者，产生第二次热重载或干扰待执行的事务。
    """
    previous = read_json(STATUS).get("clash_alive")
    if alive is None:
        alive = clash_alive()
    set_status(clash_alive=alive, guard_active=alive,
               mode="事件驱动 + 10 分钟兜底（一次性唤起，无常驻进程）")
    if not alive:
        if previous is not False:
            log("Clash 内核未运行 -> 守护定时不工作（不修改任何配置）")
        return 0, False
    if previous is not True:
        log("Clash 内核在线 -> 守护定时开始工作")

    # 客户端一重启就可能用自己缓存的 selected 把入口写回国家组，先纠正再干别的。
    # 只在检测到错误选择时才写，正常情况下零 IO、零日志。
    ensure_entry()

    if not REMOTE.exists():
        log("远程订阅文件不存在，跳过")
        return 0, False

    main = read_json(MAIN_STATE)
    current = digest()
    worker = read_json(WORKER_STATE)

    # 首次运行只记录指纹，不触发（避免刚装好就重测一遍）
    if "hash" not in main:
        # 状态文件被清空/损坏不等于「首次安装」：已有国家组与节点池说明
        # 之前维护过，必须重新收敛，不能把当前订阅直接登记为已维护。
        if (W / "country-groups.json").exists() and (W / "node-pool.json").exists():
            main["hash"] = "state-recovered"
            write_json(MAIN_STATE, main)
            log("订阅状态文件异常，按待维护处理，立即重新收敛")
        else:
            main["hash"] = current
            write_json(MAIN_STATE, main)
            log("初始化订阅指纹")
            return 0, False

    # 1) 手动点「更新订阅」导致订阅文件变化
    if current and current != main.get("hash"):
        # 失败冷却只对「导致失败的那一份订阅」生效。用户可能在冷却期内又点了
        # 一次更新订阅，或退出重启后订阅被客户端重建——那是全新的待办，不能被
        # 上一次失败晾 30 分钟（2026-11-12 实测：10:46 失败进入冷却，10:47 新
        # 订阅到达却被静默跳过，国家组半小时没更新）。
        failed_at = worker.get("last_failed_at") or 0
        cooling = (time.time() - failed_at < RETRY_GAP
                   and worker.get("last_failed_hash") == current)
        if cooling:
            if worker.get("last_cooldown_log_hash") != current:
                log("订阅维护处于失败冷却中，暂缓重试（订阅指纹未变）")
                worker["last_cooldown_log_hash"] = current
                write_json(WORKER_STATE, worker)
            # 仍有待办时不叠加 error 节点清理，避免第二个配置写者介入
            return 0, True
        worker.pop("last_cooldown_log_hash", None)
        # 事件合并：连点 N 次 / 重启 M 次只产生一次事务，且只针对最后稳定
        # 下来的那份订阅；中间版本一律跳过，不排队、不重复跑 8 分钟探测。
        target = wait_for_quiet_subscription(current)
        if target is None:
            # 有待办但未稳定：不叠加 error 节点清理，下轮自动收敛
            return 0, True
        previous_hash = main.get("hash")
        # 不在事务开始前推进正式 hash。进程被 SIGKILL/电脑关机时，内存中的
        # previous_hash 无法执行回滚；提前落盘会永久吞掉本次订阅变化。
        log("检测到订阅更新，触发国家组安全维护（目标指纹 %s）" % target[:12])
        code = 75
        for attempt in range(DEFER_RETRY_MAX + 1):
            if not clash_alive():
                code = 75                # 内核离线：保留触发，等上线后补跑
                break
            latest = digest()
            if latest != target:
                # 重试轮只做一次短防抖，不再重复长等待；真还在写就交给
                # 下一轮，避免「连点 -> 无限等稳定」的活锁。
                target = latest
                time.sleep(QUIET_TICK)
                if digest() != target:
                    log("补跑前订阅仍在写入，保留触发等下一轮")
                    code = 75
                    break
            code = run_transaction("manual", already_updated=True)
            if code != 75:
                break
            if attempt < DEFER_RETRY_MAX:
                log("维护延后，%d 秒后基于最新订阅自动补跑 (%d/%d)" %
                    (DEFER_RETRY_DELAY, attempt + 1, DEFER_RETRY_MAX))
                time.sleep(DEFER_RETRY_DELAY)
        main = read_json(MAIN_STATE)
        if code == 0:
            # 事务脚本已把它「真正验证并提交」的指纹写进 STATE。这里不再用
            # digest() 覆盖：若提交前后用户又点了更新订阅，新指纹不同，触发
            # 条件必须保留给下一轮，绝不能提前消费没验证过的新订阅。
            if main.get("hash") != target:
                main["hash"] = target
            worker.pop("last_failed_at", None)
            worker.pop("last_failed_hash", None)
        elif code == 75:
            # 内核临时离线/客户端正在重建：不消费触发，也不进入 30 分钟长冷却，
            # 下一次 10 分钟兜底即可补跑。
            main["hash"] = previous_hash
            worker.pop("last_failed_at", None)
            worker.pop("last_failed_hash", None)
            log("维护延后（内核未在线或配置刚重建），保留触发，下轮自动重试")
        else:
            # 2026-11-10 事故修复：失败不能吞掉触发条件。
            # 2026-11-12：冷却绑定订阅指纹，新订阅到达时立即放行。
            main["hash"] = previous_hash
            worker["last_failed_at"] = time.time()
            worker["last_failed_hash"] = digest()
            worker.pop("last_cooldown_log_hash", None)
            log("维护失败，30 分钟后自动重试（订阅指纹已保留）")
        write_json(MAIN_STATE, main)
        worker["last_action"] = "订阅更新维护"
        worker["last_result"] = ("成功" if code == 0 else
                                 "延后(保留触发)" if code == 75 else
                                 "失败(已回滚，30 分钟后重试)")
        worker["last_action_at"] = time.time()
        write_json(WORKER_STATE, worker)
        set_status(last_action=worker["last_action"], last_result=worker["last_result"],
                   last_action_at=worker["last_action_at"],
                   last_success_at=main.get("last_success_at"))
        return code, True

    # 2) 低频完整重测（默认每周）+ 长期缺席补跑
    # 依据 2026-11-10 实测：池中已验证实体三轮通过率 92%，新订阅未筛批次仅 40%；
    # 节点可用性由 mihomo 内建 url-test/fallback 健康检查实时兜底（零额外进程），
    # 所以「验证出口国家 + 重建国家组」这类重事务按周做即可，不必每天换一批节点。
    now = time.time()
    local = time.localtime(now)
    minute = local.tm_hour * 60 + local.tm_min
    last_ok = main.get("last_success_at") or 0
    due = (now - last_ok) >= FULL_RESCAN_GAP
    last_attempt = worker.get("last_schedule_attempt_at") or 0
    if minute >= DAILY_MINUTE and due and (now - last_attempt) > RETRY_GAP:
        log("触发周期性完整重测（距上次成功已满 7 天）")
        code = run_transaction("schedule")
        # 只有事务返回后才记尝试时间；进程在事务中被杀死时保持 due，下一次仍可补跑。
        worker["last_schedule_attempt_at"] = time.time()
        main = read_json(MAIN_STATE)
        # 周期事务会自己下载订阅，事务脚本已登记它验证过的指纹（下载后）。
        # 这里不能用 digest() 覆盖，否则会吞掉事务窗口内用户新点的更新订阅。
        if code == 0 and not main.get("hash"):
            main["hash"] = digest()
        write_json(MAIN_STATE, main)
        worker["last_action"] = "周期性完整重测"
        worker["last_result"] = ("成功" if code == 0 else
                                 "延后(保留触发)" if code == 75 else
                                 "失败(已回滚，30 分钟后重试)")
        worker["last_action_at"] = time.time()
        write_json(WORKER_STATE, worker)
        set_status(last_action=worker["last_action"], last_result=worker["last_result"],
                   last_action_at=worker["last_action_at"],
                   last_success_at=main.get("last_success_at"))
        return code, True

    set_status(last_success_at=last_ok)
    return 0, False


def mark_transition(active):
    """只在「在线/离线」状态翻转时记一条日志，避免每分钟刷屏。"""
    changed = read_json(STATUS).get("guard_active") is not active
    set_status(clash_alive=active, guard_active=active)
    return changed


def do_force_maintain():
    """处理 clash-guard maintain 写入的一次性立即维护指令。成功后才消费指令。"""
    log("收到立即维护指令，执行完整事务")
    try:
        code = run_transaction("schedule")
        main = read_json(MAIN_STATE)
        if code == 0:
            FORCE_FILE.unlink(missing_ok=True)
            # 事务脚本已登记 verified_hash；不要用 digest() 覆盖，否则会吞掉
            # force 事务窗口内用户新点的订阅更新。
            if not main.get("hash"):
                main["hash"] = digest()
            write_json(MAIN_STATE, main)
        worker = read_json(WORKER_STATE)
        worker.update({
            "last_action": "手动立即维护",
            "last_result": ("成功" if code == 0 else
                            "延后(保留指令)" if code == 75 else
                            "失败(已回滚，保留指令)"),
            "last_action_at": time.time(),
        })
        write_json(WORKER_STATE, worker)
        set_status(last_action=worker["last_action"],
                   last_result=worker["last_result"],
                   last_action_at=worker["last_action_at"],
                   last_success_at=main.get("last_success_at"))
        return code
    except Exception as exc:
        log("立即维护异常（配置未改动）: %s" % exc)
        return 1


def run_once():
    """生产模式：被 launchd 唤起一次，干完立刻退出，不留常驻进程。

    触发源：WatchPaths 订阅文件事件 / StartCalendarInterval 每日 12:30（判断点，非必然执行）/
    StartInterval 10 分钟兜底 / clash-guard maintain 显式 kickstart / 登录。
    Clash 不在线时 check() 立即返回，等于「Clash 退出，定时也退出」。
    """
    # 每次唤起都先压一次日志预算：即使本轮不写日志（例如 launchd 自己
    # 往 err.log 写了 traceback），总量也不会越过 1 MB。
    enforce_log_budget()
    if FORCE_FILE.exists():
        if not clash_alive():
            log("Clash 内核未运行，保留立即维护指令，待下次启动后执行")
            return 1
        return do_force_maintain()
    code, transaction_ran = check()
    # 仅在常规空检查后清理：事务刚跑完或仍有待办时，不叠加第二个配置写者。
    if code == 0 and not transaction_ran:
        prune_dead_nodes()
    return code


def run_loop():
    """调试模式（--loop）：常驻轮询。生产不用，避免常驻进程与重复唤醒。"""
    if not clash_alive():
        if mark_transition(False):
            log("Clash 内核未运行 -> 守护定时不启动，进程立即退出")
        return 0
    if mark_transition(True):
        log("Clash 内核在线 -> 守护定时启动")
    while True:
        if not clash_alive():
            if mark_transition(False):
                log("Clash 内核退出 -> 守护定时跟着退出")
            return 0
        if FORCE_FILE.exists():
            do_force_maintain()
            time.sleep(TICK)
            continue
        try:
            check(alive=True)
        except Exception as exc:
            log("本轮检查异常（已忽略，不改动配置）: %s" % exc)
        time.sleep(TICK)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", action="store_true", help="只打印状态")
    parser.add_argument("--once", action="store_true", help="检查一轮后退出（默认行为）")
    parser.add_argument("--loop", action="store_true", help="调试用：常驻循环，生产不用")
    parser.add_argument("--force-daily", action="store_true", help="立即跑一次完整维护（调试用）")
    args = parser.parse_args()
    GUARD_DIR.mkdir(parents=True, exist_ok=True)

    if args.status:
        print(json.dumps(read_json(STATUS), ensure_ascii=False, indent=2))
        return 0

    LOCK.touch(exist_ok=True)
    with LOCK.open("r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # 已有事务在跑；额外的唤起直接静默退出，避免刷日志与并发改动
            return 0
        if args.force_daily:
            if not clash_alive():
                print("Clash 内核未运行，拒绝执行")
                return 1
            return run_transaction("schedule")
        if args.loop:
            return run_loop()
        return run_once()


if __name__ == "__main__":
    raise SystemExit(main())
