#!/usr/bin/env python3
"""自动剔除运行配置里持续 error 的代理节点。

设计约束（用户要求 / 历史事故教训）：
  1. 本机断网时必须完全不动作——断网会让所有节点同时报 error，
     此时删除等于把节点池清空。判据：不走代理直连探测成功 + 代理出口可用。
  2. 不做「一次 error 就删」：健康检查会抖动（实测 22:35 最快节点 22:58 变 error）。
     连续 CONSECUTIVE 轮被判 error 才进入删除名单，期间恢复即清零。
  3. 先做软删除：从运行配置 proxies 与所有组引用中移除，node-pool.json 暂留实体，
     维护事务重测通过后可重新加入；生命周期由 node-identity.py 在成功完整维护后推进，
     满 30 天且至少 4 次维护仍未恢复才清除池内完整实体，墓碑另行延迟退出。
  4. 事务式：备份 -> 生成候选 -> 内核 -t 校验 -> 写回热重载 -> 出口验证 -> 失败回滚。
  5. 下限保护：任何组不能删空；美国组至少保留 MIN_US 个；error 比例过高
     （疑似上游整体故障）直接跳过本轮。

触发：clash-guard-worker.py 完成一次常规空检查后。
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

from clash_guard_profile import active_profile

W = Path(__file__).resolve().parent
HOME = Path.home()
D = HOME / "Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"
RUNTIME = D / "clash-verge.yaml"
CFG = D / "config.yaml"
GUARD = HOME / ".local/share/clash-guard-state"
WATCH = GUARD / "dead-node-watch.json"
PRUNED = GUARD / "pruned-nodes.json"
BACKUP_DIR = GUARD / "prune-backups"
_, JS, _ = active_profile()
COUNTRIES = W / "country-groups.json"
POOL_BEGIN = "/* BEGIN AUTO POOL PROXIES */"
POOL_END = "/* END AUTO POOL PROXIES */"
COUNTRY_BEGIN = "/* BEGIN AUTO COUNTRY GROUPS */"
COUNTRY_END = "/* END AUTO COUNTRY GROUPS */"
PRUNED_BEGIN = "/* BEGIN AUTO PRUNED PROXIES */"
PRUNED_END = "/* END AUTO PRUNED PROXIES */"
MIHOMO = "/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo"

CONSECUTIVE = 3           # 连续 3 轮有效观测后才删
MAX_ERROR_RATIO = 0.40   # error 占比 >40% -> 疑似上游整体抖动，整轮跳过
MIN_US = 3               # 美国组至少保留 3 个成员
US_GROUP = "🇺🇸 美国优选"
BUILTIN = {"DIRECT", "REJECT", "PASS", "COMPATIBLE", "REJECT-DROP", "GLOBAL", "REJECT-DROP"}
GROUP_TYPES = {"Selector", "URLTest", "Fallback", "LoadBalance", "Relay",
               "Direct", "Reject", "PassRule", "PASS-RULE"}
IDENTITY_KEYS = (
    "type", "server", "port", "uuid", "password", "username", "cipher", "flow", "auth",
    "network", "servername", "sni", "client-fingerprint", "alpn", "tls",
    "skip-cert-verify", "ws-opts", "grpc-opts", "h2-opts", "http-opts",
    "reality-opts", "plugin", "plugin-opts", "obfs", "obfs-password",
    "headers", "host", "path", "udp", "tfo", "ip-version", "protocol-param",
    "private-key", "public-key", "pre-shared-key", "reserved", "mtu", "ip",
)


def identity_normalize(value):
    if isinstance(value, dict):
        return {str(k): identity_normalize(v) for k, v in sorted(value.items())
                if str(k) != "name"}
    if isinstance(value, list):
        return [identity_normalize(v) for v in value]
    if isinstance(value, (bool, int, float)):
        return value
    return str(value).strip()


def fingerprint(proxy):
    body = {k: identity_normalize(proxy[k]) for k in IDENTITY_KEYS if k in proxy}
    if "server" in body:
        body["server"] = str(body["server"]).lower()
    if "port" in body:
        try:
            body["port"] = int(body["port"])
        except (TypeError, ValueError):
            pass
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def say(msg):
    print("[%s] %s" % (datetime.datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def socket_path():
    try:
        out = subprocess.check_output(
            ["pgrep", "-fl", "verge-mihomo"], text=True, timeout=6)
        for line in out.splitlines():
            if "-ext-ctl-unix" in line:
                return line.split("-ext-ctl-unix", 1)[1].strip().split()[0]
    except Exception:
        pass
    try:
        for line in CFG.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("external-controller-unix:"):
                return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return ""


def curl(args, timeout=15):
    try:
        return subprocess.run(["curl", "--silent", "--max-time", str(timeout)] + args,
                              capture_output=True, text=True, timeout=timeout + 3)
    except Exception:
        return None


def host_online():
    """不走代理的直连探测：任一可达即认为本机联网（先快后慢）。"""
    for url, limit in (("https://www.baidu.com", 4),
                       ("https://www.cloudflare.com/cdn-cgi/trace", 6)):
        r = curl(["--noproxy", "*", "-o", "/dev/null", "-w", "%{http_code}", url], limit)
        if r and r.stdout.strip().startswith("2"):
            say("本机直连正常: %s" % url)
            return True
    say("本机直连两个端点均失败 -> 判定断网，本轮不做任何清理")
    return False


def proxy_ok():
    r = curl(["-x", "http://127.0.0.1:7897", "-m", "12",
              "https://www.cloudflare.com/cdn-cgi/trace"], 15)
    if not r:
        return False
    loc = ""
    for line in (r.stdout or "").splitlines():
        if line.startswith("loc="):
            loc = line.split("=", 1)[1].strip()
    return bool(loc)


def get_proxies(sock):
    r = curl(["--unix-socket", sock, "http://localhost/proxies"], 12)
    if not r or not r.stdout.strip():
        return {}
    try:
        return json.loads(r.stdout).get("proxies", {})
    except Exception:
        return {}


def load_groups():
    """读运行配置里的组成员，用于下限保护（只读）。"""
    script = r'''
require "yaml"; require "json"
c = YAML.load_file(ARGV[0])
out = {}
(c["proxy-groups"] || []).each do |g|
  out[g["name"]] = g["proxies"] if g["proxies"].is_a?(Array)
end
puts JSON.generate(out)
'''
    try:
        out = subprocess.check_output(["ruby", "-e", script, str(RUNTIME)],
                                      text=True, timeout=90)
        return json.loads(out.strip().splitlines()[-1])
    except Exception as exc:
        say("读取组定义失败(本轮不删除): %s" % exc)
        return None


def protect_groups(dead, groups):
    """任何组不能删空；美国组至少留 MIN_US 个。返回被保护下来的节点名。"""
    kept = set()
    for name, members in groups.items():
        remain = [m for m in members if m not in dead]
        floor = MIN_US if name == US_GROUP else 1
        if len(remain) < floor:
            saved = set(members) & dead
            kept |= saved
            dead -= saved
            say("下限保护: %s 删除后剩 %d 个(< %d)，保留该组全部节点" %
                (name, len(remain), floor))
    return kept


def protect_selected(dead, proxies):
    """任何组当前 now 指向的实体节点都不删：避免热重载打断正在使用的链路，
    也避免删除用户手动钉死的具体节点。"""
    live = set()
    for name, info in proxies.items():
        if info.get("type") in GROUP_TYPES and info.get("now") in dead:
            live.add(info["now"])
    if live:
        dead -= live
        say("保护当前选中节点(不删): %s" % ", ".join(sorted(live)))
    return live


def build_candidate(dead, out_path):
    script = r'''
require "yaml"; require "json"
c = YAML.load_file(ARGV[0])
dead = JSON.parse(File.read(ARGV[1]))
before = (c["proxies"] || []).size
c["proxies"] = (c["proxies"] || []).reject { |p| dead.include?(p["name"]) }
(c["proxy-groups"] || []).each do |g|
  next unless g["proxies"].is_a?(Array)
  g["proxies"] = g["proxies"].reject { |n| dead.include?(n) }
end
File.write(ARGV[2], c.to_yaml)
puts JSON.generate({"before" => before, "after" => (c["proxies"] || []).size,
                    "groups" => (c["proxy-groups"] || []).size,
                    "group_names" => (c["proxy-groups"] || []).map { |g| g["name"] }})
'''
    names = Path("/tmp/clash-prune-dead.json")
    names.write_text(json.dumps(sorted(dead), ensure_ascii=False), encoding="utf-8")
    out = subprocess.check_output(
        ["ruby", "-e", script, str(RUNTIME), str(names), str(out_path)],
        text=True, timeout=120)
    return json.loads(out.strip().splitlines()[-1])


def yaml_proxy_defs(path):
    """读取运行 YAML 的完整实体定义，供软删除留档，不能依赖 API 简表。"""
    script = ('require "yaml";require "json";c=YAML.load_file(ARGV[0]);'
              'puts JSON.generate(c["proxies"]||[])')
    out = subprocess.check_output(["ruby", "-e", script, str(path)],
                                  text=True, timeout=60)
    return {str(p.get("name")): p for p in json.loads(out)
            if isinstance(p, dict) and p.get("name")}


def current_pruned_defs(text=None):
    """严格读取软删除快照；损坏时必须中止，不能把历史墓碑当成空列表覆盖。"""
    text = text if text is not None else JS.read_text(encoding="utf-8")
    pattern = (re.escape(PRUNED_BEGIN) + r"\s*var PRUNED_PROXIES = (.*?);\s*" +
               re.escape(PRUNED_END))
    match = re.search(pattern, text, flags=re.S)
    if not match:
        raise RuntimeError("JS 中找不到或无法解析 AUTO PRUNED PROXIES 区块")
    try:
        value = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        raise RuntimeError("JS 软删除快照 JSON 损坏") from exc
    if not isinstance(value, list) or any(not isinstance(p, dict) for p in value):
        raise RuntimeError("JS 软删除快照结构异常")
    return value


def inject_pruned_snapshot(text, pruned_defs):
    """把完整软删除实体注入 JS；JS 按完整链路指纹过滤，不按名字。"""
    pattern = re.escape(PRUNED_BEGIN) + r".*?" + re.escape(PRUNED_END)
    block = (PRUNED_BEGIN + "\nvar PRUNED_PROXIES = " +
             json.dumps(pruned_defs, ensure_ascii=False, indent=2) + ";\n" + PRUNED_END)
    updated, count = re.subn(pattern, lambda _: block, text, count=1, flags=re.S)
    if count != 1:
        raise RuntimeError("JS 中找不到 AUTO PRUNED PROXIES 区块")
    return updated


COUNTRY_REQUIRED_VARS = ("MAX_TOTAL_PROXIES", "COUNTRY_GROUPS", "NODE_LABELS",
                         "DEFAULT_GROUP", "SMART_GROUP")


def assert_country_block(text):
    """写 JS 前 fail-closed：AUTO COUNTRY GROUPS 区块必须含全部 5 个变量声明。

    node --check 只能查语法；缺 NODE_LABELS 时语法合法，但 main() 会在运行时
    抛 ReferenceError，客户端随之回退订阅原生配置、自建组全部消失。必须在文本层
    拦住，且任何写入该区块的路径都要过这道检查。
    """
    match = re.search(re.escape(COUNTRY_BEGIN) + r"(.*?)" + re.escape(COUNTRY_END),
                      text, re.S)
    if not match:
        raise RuntimeError("JS 找不到 AUTO COUNTRY GROUPS 区块")
    block = match.group(1)
    missing = [v for v in COUNTRY_REQUIRED_VARS
               if not re.search(r"\bvar\s+" + v + r"\s*=", block)]
    if missing:
        raise RuntimeError("JS AUTO COUNTRY GROUPS 缺少变量声明: %s" %
                           ", ".join(missing))


def sync_restart_snapshot(dead_names, dead_fps, pruned_defs=None):
    """按完整链路指纹同步 JS 恢复池，国家组再按被删实体的当前名字清理。

    同名不等于同一实体；恢复池若含同名新链路，绝不能因旧链路软删除而误删。
    """
    text = JS.read_text(encoding="utf-8")
    pattern = (re.escape(POOL_BEGIN) + r"\s*var POOL_PROXIES = (.*?);\s*" +
               re.escape(POOL_END))
    match = re.search(pattern, text, flags=re.S)
    if not match:
        raise RuntimeError("JS 中找不到 AUTO POOL PROXIES 区块")
    items = json.loads(match.group(1))
    items = [p for p in items if isinstance(p, dict) and fingerprint(p) not in dead_fps]
    block = (POOL_BEGIN + "\nvar POOL_PROXIES = " +
             json.dumps(items, ensure_ascii=False, indent=2) + ";\n" + POOL_END)
    new_text, count = re.subn(pattern, lambda _: block, text, count=1, flags=re.S)
    if count != 1:
        raise RuntimeError("JS 恢复池更新数量异常")

    countries = read_json(COUNTRIES, {})
    groups = countries.get("groups")
    if not isinstance(groups, list):
        raise RuntimeError("country-groups.json 结构异常")
    had_us = any(g.get("name") == US_GROUP for g in groups)
    for group in groups:
        if isinstance(group, dict) and isinstance(group.get("nodes"), list):
            group["nodes"] = [n for n in group["nodes"] if n not in dead_names]
    groups[:] = [g for g in groups if g.get("nodes")]
    us = next((g for g in groups if g.get("name") == US_GROUP), None)
    if had_us and (not us or len(us.get("nodes", [])) < MIN_US):
        raise RuntimeError("同步快照后美国组低于下限，拒绝提交")

    # COUNTRY_GROUPS 是 JS 重建代理组的成员来源，必须和 JSON 快照同步。
    country_pattern = (re.escape(COUNTRY_BEGIN) + r".*?" + re.escape(COUNTRY_END))
    try:
        cap = json.loads((W / "clash-guard-required-config.json").read_text(
            encoding="utf-8")).get("max_total_proxies", 50)
        if not isinstance(cap, int) or isinstance(cap, bool) or not 10 <= cap <= 300:
            cap = 50
    except (OSError, ValueError, TypeError):
        cap = 50
    # NODE_LABELS / MAX_TOTAL_PROXIES 必须与 COUNTRY_GROUPS 一起写回。
    # JS 的 applyNodeLabels() 直接读 NODE_LABELS[key]，缺失会抛 ReferenceError，
    # 导致整个 script profile 执行失败、客户端回退订阅原生配置、自建组全部消失。
    country_block = (COUNTRY_BEGIN + "\nvar MAX_TOTAL_PROXIES = " + str(cap) + ";\n" +
                     "var USE_VERIFIED_POOL = " + json.dumps(bool(countries.get("verified_only"))) + ";\n" +
                     "var COUNTRY_GROUPS = " +
                     json.dumps(groups, ensure_ascii=False, indent=2) + ";\n" +
                     "var NODE_LABELS = " +
                     json.dumps(countries.get("labels", {}), ensure_ascii=False, indent=2) + ";\n" +
                     "var DEFAULT_GROUP = " + json.dumps(countries.get("default_group", US_GROUP), ensure_ascii=False) + ";\n" +
                     "var SMART_GROUP = " + json.dumps(countries.get("smart_group", "🚦 智能出口"), ensure_ascii=False) + ";\n" +
                     COUNTRY_END)
    new_text, country_count = re.subn(country_pattern, lambda _: country_block,
                                      new_text, count=1, flags=re.S)
    if country_count != 1:
        raise RuntimeError("JS 国家组快照更新数量异常")
    if pruned_defs is not None:
        new_text = inject_pruned_snapshot(new_text, pruned_defs)

    assert_country_block(new_text)
    JS.write_text(new_text, encoding="utf-8")
    write_json(COUNTRIES, countries)
    return len(items)


def restore_sidecars(js_backup, countries_backup):
    JS.write_bytes(js_backup)
    COUNTRIES.write_bytes(countries_backup)


def reload_config(sock):
    body = json.dumps({"path": str(RUNTIME)}, ensure_ascii=False)
    r = curl(["--unix-socket", sock, "-X", "PUT", "-H", "Content-Type: application/json",
              "-d", body, "-o", "/dev/null", "-w", "%{http_code}",
              "http://localhost/configs"], 15)
    return bool(r and r.stdout.strip() in ("200", "204"))


def restore_optional(path, content):
    if content is None:
        path.unlink(missing_ok=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def rollback_files_and_kernel(backup, js_backup, countries_backup, sock):
    """恢复三份持久文件并核验旧配置是否重新加载。"""
    shutil.copy2(backup, RUNTIME)
    restore_sidecars(js_backup, countries_backup)
    reloaded = reload_config(sock)
    if not reloaded:
        say("警告：文件已回滚，但内核重载旧配置失败，需等待客户端重启")
    return reloaded


def keep_recent_backups(n=3):
    try:
        files = sorted(BACKUP_DIR.glob("clash-verge-*.yaml"), key=lambda p: p.stat().st_mtime)
        for old in files[:-n]:
            old.unlink(missing_ok=True)
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只报告，不改任何文件")
    ap.add_argument("--force", action="store_true", help="跳过连续观测，立即按当前 error 清理（仍保留全部保护）")
    args = ap.parse_args()

    # 与安全维护事务共用同一把锁：Clash守护「清理」是用户可直接触发的入口，
    # 若与订阅维护并发，双方会互相覆盖 RUNTIME/JS 或把对方已提交的结果回滚。
    lock_path = W / ".safe-country-update.lock"
    lock_path.touch(exist_ok=True)
    with lock_path.open("r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            say("已有维护事务在跑，本轮清理跳过（避免并发改写配置）")
            return 0
        return run_cleanup(args)


def run_cleanup(args):
    if not RUNTIME.exists():
        say("运行配置不存在，退出")
        return 1
    sock = socket_path()
    if not sock or not Path(sock).exists():
        say("Clash 内核未运行，退出")
        return 0

    # --- 保护 2：内核 API 可用（纯本地 unix socket，零外网流量）---
    proxies = get_proxies(sock)
    if not proxies:
        say("内核 /proxies 无响应，本轮跳过")
        return 0

    ents = {k: v for k, v in proxies.items()
            if k not in BUILTIN and v.get("type") and v.get("type") not in GROUP_TYPES}
    err = {k for k, v in ents.items() if v.get("alive") is False}
    ratio = len(err) / max(len(ents), 1)
    say("实体节点 %d 个，error %d 个（占比 %.0f%%）" % (len(ents), len(err), ratio * 100))

    # --- 保护 3：整体故障误判 ---
    if ratio > MAX_ERROR_RATIO:
        say("error 占比 %.0f%% 超过阈值 %.0f%% -> 疑似上游整体故障，本轮跳过" %
            (ratio * 100, MAX_ERROR_RATIO * 100))
        return 0
    if not err:
        # 常态路径：没有 error 就直接结束，不发任何外网探测、不解析 YAML、不写日志。
        # 常规空检查仅请求本地 unix socket，资源开销可忽略。
        say("无 error 节点，无需清理")
        if not args.dry_run:
            write_json(WATCH, {})
        return 0

    # --- 保护 1：本机断网（只在确实要判断 error 节点时才发外网探测）---
    if not host_online():
        return 0

    # --- 连续观测（按完整链路指纹，不按名字）---
    # 动态订阅里同名可能已换成完全不同的实体；旧实体的失败次数绝不能继承。
    # 只有出现 error 时才解析运行 YAML，常态路径仍是零 YAML 开销。
    watch = read_json(WATCH, {})
    if not isinstance(watch, dict):
        watch = {}
    try:
        current_defs = yaml_proxy_defs(RUNTIME)
    except Exception as exc:
        say("读取运行配置实体失败(本轮不删除): %s" % exc)
        return 0
    observed = {}
    for name in err:
        proxy = current_defs.get(name)
        fp = fingerprint(proxy) if proxy else ""
        old = watch.get(name)
        old_fp, old_count = ("", 0)
        if isinstance(old, dict):
            old_fp = old.get("fingerprint") or ""
            old_count = int(old.get("count") or 0)
        elif isinstance(old, int):
            # 兼容旧版按名字计数：无法确认同一实体，保守从 1 重新计。
            old_count = 1
        count = old_count + 1 if fp and fp == old_fp else 1
        observed[name] = {"fingerprint": fp, "count": count}
    watch = observed
    if not args.dry_run:
        write_json(WATCH, watch)

    dead = (set(err) if args.force else
            {n for n, v in watch.items() if isinstance(v, dict)
             and int(v.get("count") or 0) >= CONSECUTIVE})
    if not dead:
        say("连续观测未满 %d 轮，暂不删除（计数: %s）" %
            (CONSECUTIVE, ", ".join("%s=%d" % (n, v.get("count", 0))
                                   for n, v in sorted(watch.items())[:8])))
        return 0

    # --- 保护 4/5：组下限 + 当前选中节点 ---
    groups = load_groups()
    if groups is None:
        say("组定义不可读，本轮不删除任何节点")
        return 0
    dead = set(dead)
    protect_groups(dead, groups)
    protect_selected(dead, proxies)
    if not dead:
        say("全部候选节点被下限保护，本轮不删除")
        return 0
    say("拟删除 %d 个: %s" % (len(dead), ", ".join(sorted(dead))))

    if args.dry_run:
        say("演练模式：未改任何文件")
        return 0

    # --- 事务：备份 -> 候选 -> 内核校验 ---
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = BACKUP_DIR / ("clash-verge-%s.yaml" % stamp)
    shutil.copy2(RUNTIME, backup)
    # 软删除实体必须从删除前 YAML 取完整定义；mihomo /proxies API 的实体项
    # 只含健康状态和延迟，不含 server/port，历史上因此留下过空地址记录。
    original_defs = yaml_proxy_defs(backup)
    js_backup = JS.read_bytes()
    countries_backup = COUNTRIES.read_bytes()
    candidate = Path("/tmp/clash-prune-candidate-%s.yaml" % stamp)
    try:
        stat = build_candidate(dead, candidate)
        say("候选配置: 节点 %d -> %d，组 %d" %
            (stat["before"], stat["after"], stat["groups"]))
        if stat["after"] < 1:
            raise RuntimeError("候选配置节点为空，拒绝提交")
        # 关键门禁：运行配置若已被客户端回退成订阅原生组，绝不能拿它当基准
        # 重建并热重载，否则回退状态会被固化（2026-11-13 事故链的后半段）。
        smart = read_json(COUNTRIES, {}).get("smart_group") or "🚦 智能出口"
        if smart not in (stat.get("group_names") or []):
            raise RuntimeError(
                "候选配置缺少「%s」组，疑似增强脚本失效后客户端已回退原生配置，拒绝提交" % smart)
        test = subprocess.run([MIHOMO, "-t", "-f", str(candidate), "-d", str(D)],
                              capture_output=True, text=True, timeout=90)
        if "successful" not in ((test.stdout or "") + (test.stderr or "")).lower():
            raise RuntimeError("内核校验失败: " +
                               ((test.stdout or "") + (test.stderr or "")).strip()[-200:])
    except Exception as exc:
        say("候选生成/校验失败，未改动配置: %s" % exc)
        candidate.unlink(missing_ok=True)
        return 1

    # 所有可能抛错的墓碑解析和删除实体校验必须在覆盖生产 RUNTIME 前完成。
    # 否则 JS 墓碑损坏时会留下“磁盘配置已删、侧车和内核仍旧”的半提交。
    try:
        pruned_defs = current_pruned_defs(js_backup.decode("utf-8"))
        known = {fingerprint(p) for p in pruned_defs}
        for name in sorted(dead):
            p = original_defs.get(name)
            if not p:
                continue
            key = fingerprint(p)
            if key not in known:
                pruned_defs.append(p)
                known.add(key)
        dead_fps = {fingerprint(original_defs[name]) for name in dead if name in original_defs}
        if len(dead_fps) != len(dead):
            missing_defs = sorted(name for name in dead if name not in original_defs)
            raise RuntimeError("删除实体缺少完整定义，拒绝按名字降级: " + ", ".join(missing_defs))
        shutil.copy2(candidate, RUNTIME)
        restart_count = sync_restart_snapshot(dead, dead_fps, pruned_defs)
    except Exception as exc:
        rollback_files_and_kernel(backup, js_backup, countries_backup, sock)
        say("重启恢复快照同步失败，已回滚: %s" % exc)
        candidate.unlink(missing_ok=True)
        return 1
    if not reload_config(sock):
        rollback_files_and_kernel(backup, js_backup, countries_backup, sock)
        say("热重载失败，运行配置与重启快照已恢复")
        candidate.unlink(missing_ok=True)
        return 1
    time.sleep(2)

    # --- 提交后验证：出口必须还能通 ---
    ok = sum(1 for _ in range(3) if proxy_ok())
    say("热重载后出口采样: %d/3 成功" % ok)
    if ok == 0:
        rollback_files_and_kernel(backup, js_backup, countries_backup, sock)
        say("出口全部失败，运行配置与重启快照已恢复")
        candidate.unlink(missing_ok=True)
        return 1

    # --- 提交成功：记软删除名单，供维护事务恢复。侧车写入同样属于事务，
    # 任一写失败必须恢复配置、JS、国家组、PRUNED 和 WATCH。
    pruned_backup = PRUNED.read_bytes() if PRUNED.exists() else None
    watch_backup = WATCH.read_bytes() if WATCH.exists() else None
    try:
        pruned = read_json(PRUNED, {"nodes": []})
        if not isinstance(pruned, dict) or not isinstance(pruned.get("nodes"), list):
            raise RuntimeError("软删除状态结构异常，拒绝覆盖")
        existing_fps = {x.get("fingerprint") for x in pruned["nodes"]
                        if isinstance(x, dict) and x.get("fingerprint")}
        # 兼容历史记录：用本次已知的完整定义补齐指纹，不以 name 作为实体身份。
        for item in pruned["nodes"]:
            if not isinstance(item, dict) or item.get("fingerprint"):
                continue
            matches = [p for p in pruned_defs
                       if str(p.get("server", "")).lower() == str(item.get("server", "")).lower()
                       and str(p.get("port", "")) == str(item.get("port", ""))]
            if len(matches) == 1:
                item["fingerprint"] = fingerprint(matches[0])
                existing_fps.add(item["fingerprint"])
        for name in sorted(dead):
            p = original_defs.get(name, {})
            fp = fingerprint(p) if p else ""
            if fp and fp not in existing_fps:
                pruned["nodes"].append({
                    "name": name,
                    "server": p.get("server", ""),
                    "port": p.get("port", ""),
                    "fingerprint": fp,
                    "successful_maintenance_count": 0,
                    "fingerprint_fields": {k: p.get(k) for k in
                        ("type", "server", "port", "uuid", "servername", "network") if k in p},
                    "pruned_at": datetime.datetime.now().isoformat(timespec="seconds"),
                })
                existing_fps.add(fp)
        pruned["updated_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        pruned["note"] = ("两阶段淘汰：先从运行配置软删除；成功完整维护重测可恢复；"
                          "满30天且至少4次维护仍未恢复才清除节点池完整实体；"
                          "原订阅连续30天不再出现后再清除指纹墓碑")
        write_json(PRUNED, pruned)
        for name in dead:
            watch.pop(name, None)
        write_json(WATCH, watch)
    except Exception as exc:
        restore_optional(PRUNED, pruned_backup)
        restore_optional(WATCH, watch_backup)
        rollback_files_and_kernel(backup, js_backup, countries_backup, sock)
        say("软删除状态写入失败，整笔清理已回滚: %s" % exc)
        candidate.unlink(missing_ok=True)
        return 1
    keep_recent_backups()
    say("清理完成，重启恢复池剩 %d 个，备份: %s" % (restart_count, backup.name))
    candidate.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
