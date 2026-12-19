#!/usr/bin/env python3
"""按完整连接指纹去重，维护跨订阅批次的本机历史池。

新订阅节点达到 200 ms 门槛才入池。每轮在隔离内核复测订阅与历史节点，
历史节点只补本轮缺口。连续三次可靠的失败复测淘汰旧记录。
手动移除另记录指纹排除状态，后续订阅维护不会重新收录。
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from clash_guard_profile import active_profile

W = Path(__file__).resolve().parent
POOL = W / "node-pool.json"
D = Path.home() / "Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"
REMOTE, JS, _ = active_profile()
PRUNED = Path.home() / ".local/share/clash-guard-state/pruned-nodes.json"
POOL_DELAY_LIMIT = 200
POOL_FAILURE_LIMIT = 3
LOCK = W / ".safe-country-update.lock"
# 最终实体总数硬顶（默认，可配置）：单批订阅节点全收，但要给客户端列表封顶。
# 上游订阅 每次订阅换一批 IP，历史池会不断攒旧入口；不封顶列表就会一直涨。
# 可用实体数仍允许超过单批订阅数（如订阅 35 -> 最多 50），但绝不超过硬顶。
# 由 clash-guard-required-config.json 的 max_total_proxies 覆盖。
HARD_CAP_DEFAULT = 50
REQUIRED_CONFIG = W / "clash-guard-required-config.json"
PURGE_AFTER_DAYS = 30        # 软删除满 30 天才允许清除池内完整实体
PURGE_AFTER_MAINTENANCES = 4 # 且至少经历 4 次成功完整维护
TOMBSTONE_ABSENT_DAYS = 30   # 原订阅连续 30 天不再出现后清除指纹墓碑
PRUNED_BEGIN = "/* BEGIN AUTO PRUNED PROXIES */"
PRUNED_END = "/* END AUTO PRUNED PROXIES */"
SELECTORS = ["🚀 节点选择", "🐟 漏网之鱼", "☁️ CloudFlareCDN"]

# 参与指纹的字段。name 故意排除；任何影响「连到哪、怎么连」的字段都要在这里。
IDENTITY_KEYS = (
    "type", "server", "port", "uuid", "password", "username", "cipher", "flow", "auth",
    "network", "servername", "sni", "client-fingerprint", "alpn", "tls",
    "skip-cert-verify", "ws-opts", "grpc-opts", "h2-opts", "http-opts",
    "reality-opts", "plugin", "plugin-opts", "obfs", "obfs-password",
    "headers", "host", "path", "udp", "tfo", "ip-version", "protocol-param",
    "private-key", "public-key", "pre-shared-key", "reserved", "mtu", "ip",
)


def now_iso():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _normalize(value):
    if isinstance(value, dict):
        return {str(k): _normalize(v) for k, v in sorted(value.items())
                if str(k) != "name"}
    if isinstance(value, list):
        return [_normalize(v) for v in value]
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    return str(value).strip()


def fingerprint(proxy):
    """链路指纹：只由连接参数决定，与节点名无关。"""
    if not isinstance(proxy, dict):
        return hashlib.sha256(str(proxy).encode()).hexdigest()
    body = {}
    for key in IDENTITY_KEYS:
        if key in proxy:
            body[key] = _normalize(proxy[key])
    if "server" in body:
        body["server"] = str(body["server"]).lower()
    if "port" in body:
        try:
            body["port"] = int(body["port"])
        except (TypeError, ValueError):
            pass
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False,
                     separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def yaml_proxies(path):
    """借 Ruby 的 YAML 读节点字典（本机 Python 无 PyYAML）。"""
    code = ('require "yaml"; require "json"; '
            'c=YAML.load_file(ARGV[0]); puts JSON.generate(c["proxies"]||[])')
    out = subprocess.check_output(
        ["ruby", "-ryaml", "-rjson", "-e", code, str(path)], text=True)
    return [p for p in json.loads(out) if isinstance(p, dict)]


def load_pool():
    """不存在时初始化空池；已存在但损坏时必须中止，防止覆盖丢失历史实体。"""
    if not POOL.exists():
        return {"updated_at": None, "nodes": []}
    try:
        data = json.loads(POOL.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError("node-pool.json 无法解析，拒绝按空池覆盖") from exc
    if (not isinstance(data, dict) or not isinstance(data.get("nodes"), list)
            or not isinstance(data.get("excluded_fingerprints", []), list)):
        raise RuntimeError("node-pool.json 结构异常，拒绝按空池覆盖")
    return data


def save_pool(data):
    tmp = POOL.with_suffix(".json.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(data, handle, ensure_ascii=False, indent=2)
    tmp.replace(POOL)


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def parse_time(value):
    if not value:
        return 0.0
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def pruned_defs(text=None):
    """严格读取软删除墓碑；只有 JS 文件确实不存在时才允许初始化为空。

    已存在的 JS 若区块缺失、JSON 损坏或数组中混有非对象，必须中止维护。
    否则生命周期更新会把“读取失败”误认为“没有墓碑”，再把历史黑名单覆盖为空。
    """
    if text is None:
        if not JS.exists():
            return []
        text = JS.read_text(encoding="utf-8")
    pattern = (re.escape(PRUNED_BEGIN) + r"\s*var PRUNED_PROXIES = (.*?);\s*" +
               re.escape(PRUNED_END))
    match = re.search(pattern, text, flags=re.S)
    if not match:
        raise RuntimeError("JS 中找不到 AUTO PRUNED PROXIES 区块")
    try:
        items = json.loads(match.group(1))
    except Exception as exc:
        raise RuntimeError("JS 软删除墓碑 JSON 损坏") from exc
    if not isinstance(items, list) or any(not isinstance(p, dict) for p in items):
        raise RuntimeError("JS 软删除墓碑结构异常")
    return items


def inject_pruned_defs(text, items):
    pattern = re.escape(PRUNED_BEGIN) + r".*?" + re.escape(PRUNED_END)
    block = (PRUNED_BEGIN + "\nvar PRUNED_PROXIES = " +
             json.dumps(items, ensure_ascii=False, indent=2) + ";\n" + PRUNED_END)
    updated, count = re.subn(pattern, lambda _: block, text, count=1, flags=re.S)
    if count != 1:
        raise RuntimeError("JS 中找不到 AUTO PRUNED PROXIES 区块")
    return updated


def proxy_hint_matches(record, proxy):
    """仅用于把历史记录迁移到完整指纹；正式判同始终使用 fingerprint。"""
    if record.get("server") and str(record.get("server")).lower() != str(proxy.get("server", "")).lower():
        return False
    if record.get("port") and str(record.get("port")) != str(proxy.get("port", "")):
        return False
    fields = record.get("fingerprint_fields") or {}
    for key in ("type", "uuid", "servername", "sni", "network"):
        if key in fields and str(fields[key]) != str(proxy.get(key, "")):
            return False
    return True


def validate_js_text(text):
    """生命周期更新提交前做 fail-closed 的 JS 结构与语法校验。"""
    for marker in (PRUNED_BEGIN, PRUNED_END,
                   "/* BEGIN AUTO POOL PROXIES */", "/* END AUTO POOL PROXIES */",
                   "/* BEGIN AUTO COUNTRY GROUPS */", "/* END AUTO COUNTRY GROUPS */"):
        if text.count(marker) != 1:
            raise RuntimeError("JS 标记数量异常: " + marker)
    # node --check 只验证语法。缺 NODE_LABELS 这类变量声明时语法依然合法，
    # 但 main() 运行时抛 ReferenceError，客户端会回退订阅原生配置、自建组全消失。
    # 因此必须在文本层把 5 个注入变量一并锁死（2026-11-13 事故）。
    country = re.search(r"/\* BEGIN AUTO COUNTRY GROUPS \*/(.*?)"
                        r"/\* END AUTO COUNTRY GROUPS \*/", text, re.S)
    if not country:
        raise RuntimeError("JS 找不到 AUTO COUNTRY GROUPS 区块")
    required = ("MAX_TOTAL_PROXIES", "COUNTRY_GROUPS", "NODE_LABELS",
                "DEFAULT_GROUP", "SMART_GROUP")
    missing = [v for v in required
               if not re.search(r"\bvar\s+" + v + r"\s*=", country.group(1))]
    if missing:
        raise RuntimeError("JS AUTO COUNTRY GROUPS 缺少变量声明: " + ", ".join(missing))
    candidates = [os.environ.get("NODE"), str(Path.home() / ".local/bin/node"),
                  "/opt/homebrew/bin/node", "/usr/local/bin/node", "/usr/bin/node"]
    for pattern in (".nvm/versions/node/*/bin/node",
                    ".volta/tools/image/node/*/bin/node"):
        try:
            candidates += [str(p) for p in sorted(Path.home().glob(pattern), reverse=True)]
        except OSError:
            pass
    node = next((p for p in candidates if p and Path(p).is_file() and os.access(p, os.X_OK)), None)
    if not node:
        raise RuntimeError("找不到 node，拒绝在未做语法校验时提交生命周期 JS")
    tmp = JS.with_name(JS.stem + ".lifecycle-check.js")
    try:
        tmp.write_text(text, encoding="utf-8")
        result = subprocess.run([node, "--check", str(tmp)], capture_output=True,
                                text=True, timeout=30)
        if result.returncode != 0:
            raise RuntimeError("生命周期 JS 语法校验失败: " +
                               ((result.stdout or "") + (result.stderr or ""))[-500:])
    finally:
        tmp.unlink(missing_ok=True)


def update_pruned_lifecycle(qualified_proxies, now=None):
    """在一次成功完整维护后推进软删除生命周期。

    阶段一：软删除满 30 天且累计 4 次成功维护仍未恢复，才从节点池清除完整实体。
    阶段二：精简指纹墓碑继续阻止旧订阅复活；原订阅连续 30 天不再出现才清除。
    返回软删除状态、JS 与生命周期统计。
    """
    now = now or time.time()
    state = load_json(PRUNED, {"nodes": []})
    if not isinstance(state, dict) or not isinstance(state.get("nodes"), list):
        state = {"nodes": []}
    js_text = JS.read_text(encoding="utf-8")
    tombstones = pruned_defs(js_text)
    tomb_by_fp = {fingerprint(p): p for p in tombstones}

    # 兼容旧记录：从 JS 中的完整实体补上正式指纹；绝不按名字单独判同。
    records = []
    recorded_fps = set()
    for raw in state.get("nodes", []):
        if not isinstance(raw, dict):
            continue
        record = dict(raw)
        fp = record.get("fingerprint")
        if not fp:
            matches = [f for f, p in tomb_by_fp.items() if proxy_hint_matches(record, p)]
            if len(matches) == 1:
                fp = matches[0]
                record["fingerprint"] = fp
        if fp and fp not in recorded_fps:
            record.setdefault("successful_maintenance_count", 0)
            records.append(record)
            recorded_fps.add(fp)
    # 兼容旧版按 name 去重造成的缺记录：每个完整链路墓碑都必须有独立生命周期。
    migration_time = state.get("updated_at") or now_iso()
    for fp, proxy in tomb_by_fp.items():
        if fp in recorded_fps:
            continue
        records.append({
            "name": proxy.get("name", ""),
            "server": proxy.get("server", ""),
            "port": proxy.get("port", ""),
            "fingerprint": fp,
            "successful_maintenance_count": 0,
            "fingerprint_fields": {k: proxy.get(k) for k in
                ("type", "server", "port", "uuid", "servername", "network") if k in proxy},
            "pruned_at": migration_time,
            "migrated_from_legacy_tombstone": True,
        })
        recorded_fps.add(fp)

    qualified_fps = {fingerprint(p) for p in qualified_proxies}
    subscription_fps = set()
    if REMOTE.exists():
        try:
            subscription_fps = {fingerprint(p) for p in yaml_proxies(REMOTE)}
        except Exception:
            # 订阅不可读时不累计“不再出现”时间，宁可多留墓碑也不误放旧实体。
            subscription_fps = None

    kept_records = []
    restored_fps, physical_purged_fps, tombstone_purged_fps = set(), set(), set()
    for record in records:
        fp = record["fingerprint"]
        if fp in qualified_fps:
            restored_fps.add(fp)
            continue
        record["successful_maintenance_count"] = int(record.get("successful_maintenance_count", 0)) + 1
        record["last_maintenance_at"] = now_iso()
        age = now - parse_time(record.get("pruned_at"))
        if (not record.get("pool_entity_purged_at") and
                age >= PURGE_AFTER_DAYS * 86400 and
                record["successful_maintenance_count"] >= PURGE_AFTER_MAINTENANCES):
            record["pool_entity_purged_at"] = now_iso()
            physical_purged_fps.add(fp)

        if subscription_fps is None or fp in subscription_fps:
            record.pop("subscription_absent_since", None)
        elif not record.get("subscription_absent_since"):
            record["subscription_absent_since"] = now_iso()

        absent_since = record.get("subscription_absent_since")
        absent_age = now - parse_time(absent_since) if absent_since else 0
        if (record.get("pool_entity_purged_at") and absent_since and
                absent_age >= TOMBSTONE_ABSENT_DAYS * 86400):
            tombstone_purged_fps.add(fp)
            continue
        kept_records.append(record)

    removed_tombstone_fps = restored_fps | tombstone_purged_fps
    new_tombstones = [p for p in tombstones if fingerprint(p) not in removed_tombstone_fps]
    new_js_text = inject_pruned_defs(js_text, new_tombstones)

    state["nodes"] = kept_records
    state["updated_at"] = now_iso()
    state["lifecycle"] = {
        "pool_entity_retention_days": PURGE_AFTER_DAYS,
        "minimum_successful_maintenances": PURGE_AFTER_MAINTENANCES,
        "tombstone_absent_days": TOMBSTONE_ABSENT_DAYS,
        "identity": "full-link-fingerprint-without-name",
    }
    state["fingerprint_snapshot_count"] = len(new_tombstones)
    state["fingerprint_snapshot_updated_at"] = now_iso()

    return state, new_js_text, {
        "restored": len(restored_fps),
        "pool_purged": len(physical_purged_fps),
        "tombstones_purged": len(tombstone_purged_fps),
    }


def candidate_cap():
    """最终实体总数硬顶，可由必需参数源覆盖；读不到/不合法时安全回退 50。

    服务端订阅数量可随时调整，但客户端列表不会超过这个值。
    兼容旧键 max_candidate_proxies / candidate_soft_cap。
    """
    try:
        cfg = json.loads(REQUIRED_CONFIG.read_text(encoding="utf-8"))
        value = (cfg.get("max_total_proxies")
                 or cfg.get("max_candidate_proxies")
                 or cfg.get("candidate_soft_cap"))
        if isinstance(value, int) and not isinstance(value, bool) and 10 <= value <= 300:
            return value
    except (OSError, ValueError, TypeError):
        pass
    return HARD_CAP_DEFAULT


def pool_entries(pool):
    excluded = set(pool.get("excluded_fingerprints", []))
    entries = {}
    for entry in pool["nodes"]:
        if isinstance(entry, dict) and isinstance(entry.get("proxy"), dict):
            fp = fingerprint(entry["proxy"])
            if fp not in excluded:
                entries[fp] = entry
    return entries


def alias_for(name, used, all_names, proxy):
    """同名不同实体时按物理入口起别名，不再用无辨识度的 #n1 后缀。

    订阅原名只是槽位（同一名字可能指向不同 IP），这里用 server:port 让
    内部候选配置也能一眼区分；最终展示名由 apply-clash-optimization.rb /
    Script profile 统一改成「地区 + 物理入口」。
    """
    endpoint = "%s:%s" % (str(proxy.get("server", "?")).lower(),
                          proxy.get("port", "?"))
    base = "入口 " + endpoint
    candidate = base
    i = 1
    while candidate in used or candidate in all_names:
        i += 1
        candidate = "%s #%d" % (base, i)
    return candidate


def build_plan(runtime_path, subscription_path, keep_names=None):
    """本批订阅和历史池都参与隔离复测，正式配置的容量在探测后计算。"""
    current = {}
    for proxy in yaml_proxies(subscription_path):
        current.setdefault(fingerprint(proxy), proxy)
    pool = pool_entries(load_pool())
    preferred = {fingerprint(p): p["name"] for p in yaml_proxies(runtime_path)
                 if p.get("name") in (keep_names or [])} if keep_names else {}
    merged, used = [], set()
    known_names = {p.get("name") for p in current.values()}
    candidates = {**{fp: entry["proxy"] for fp, entry in pool.items()}, **current}
    for fp in dict.fromkeys([*current, *pool]):
        proxy = dict(candidates[fp])
        name = preferred.get(fp) or proxy["name"]
        if name in used or name in {"DIRECT", "REJECT", "GLOBAL"}:
            name = alias_for(name, used, known_names, proxy)
        used.add(name)
        proxy["name"] = name
        merged.append(proxy)

    config = load_json(REQUIRED_CONFIG, {})
    cap = candidate_cap()
    region_reserve = min(len(config.get("regions") or [])
                         * int(config.get("template_count") or 12), cap // 2)
    return {"proxies": merged, "selector_names": SELECTORS,
            "subscription_fingerprints": list(current),
            "history_fingerprints": list(pool),
            "preferred_fingerprints": list(preferred),
            "target": min(len(current), max(1, cap - region_reserve))}


def select_verified(plan, results):
    """先保留本批通过节点，再按延迟补缺；无延迟读数的可用节点排最后。"""
    current = plan["subscription_fingerprints"]
    history = set(plan["history_fingerprints"])
    preferred = set(plan["preferred_fingerprints"])
    passed = {r["fingerprint"]: r for r in results if r.get("qualified")}
    current_verified = [fp for fp in current if fp in passed]
    current_verified.sort(key=lambda fp: fp not in preferred)
    selected = current_verified[:plan["target"]]
    current_set = set(current)
    available = [fp for fp in passed if fp in history and fp not in current_set]
    available.sort(key=lambda fp: (
        fp not in preferred, passed[fp].get("delay_ms") or float("inf"), fp))
    fills = available[:max(0, plan["target"] - len(selected))]
    return selected, fills


def evolve_pool(pool, report, source_proxies, display_proxies):
    """保存所有新达标节点，更新实测历史记录，累计可信失败。"""
    existing = pool_entries(pool)
    excluded = set(pool.get("excluded_fingerprints", []))
    current = set(report["subscription_fingerprints"])
    results = {r["fingerprint"]: r for r in report["results"]}
    # 新订阅超过 75% 未通过时按整体异常处理。未探到的节点也不记失败。
    current_good = sum(bool(results.get(fp, {}).get("qualified")) for fp in current)
    count_failures = current_good > 0 and current_good * 4 >= len(current)
    source = {fingerprint(p): p for p in source_proxies}
    display = {fingerprint(p): p for p in display_proxies}
    now = time.time()
    removed = 0
    for fp, result in results.items():
        if fp in excluded or fp not in source:
            continue
        entry = existing.get(fp)
        delay = result.get("delay_ms")
        fast = type(delay) is int and 0 < delay <= POOL_DELAY_LIMIT
        if result.get("qualified") and (entry or (fp in current and fast)):
            proxy = dict(display.get(fp) or (entry or {}).get("proxy") or source[fp])
            existing[fp] = {
                "name": proxy["name"], "proxy": proxy, "fingerprint": fp,
                "loc": result.get("loc"), "colo": next(iter(result.get("colos") or []), None),
                "delay_ms": delay, "last_verified_at": now, "verified_at_text": now_iso(),
                "consecutive_failures": 0,
            }
            continue
        reason = result.get("rejected_reason") or ""
        failed_retest = (reason.endswith(("_unreachable", "_chain_unverified"))
                         or result.get("drifty"))
        if entry and count_failures and failed_retest:
            failures = entry.get("consecutive_failures", 0) + 1
            if failures >= POOL_FAILURE_LIMIT:
                del existing[fp]
                removed += 1
            else:
                existing[fp] = {**entry, "consecutive_failures": failures}

    return {"updated_at": now_iso(), "nodes": list(existing.values()),
            "excluded_fingerprints": sorted(excluded)}, removed, count_failures


def update_pool(config_path, map_path, source_path):
    """在热重载及出口验证成功后，与现有软删除状态一同提交。"""
    report = json.loads(Path(map_path).read_text(encoding="utf-8"))
    proxies = yaml_proxies(config_path)
    selected = set(report["selected_fingerprints"])
    qualified_proxies = [p for p in proxies if fingerprint(p) in selected]
    if not qualified_proxies:
        raise RuntimeError("最终配置里找不到任何实测合格节点")
    pool_before = load_pool()
    data, removed, count_failures = evolve_pool(
        pool_before, report, yaml_proxies(source_path), proxies)
    pool_backup = POOL.read_bytes() if POOL.exists() else None
    state_backup = PRUNED.read_bytes() if PRUNED.exists() else None
    js_backup = JS.read_bytes()
    try:
        state, new_js_text, lifecycle = update_pruned_lifecycle(qualified_proxies)
        validate_js_text(new_js_text)
        save_pool(data)
        save_json(PRUNED, state)
        tmp_js = JS.with_suffix(JS.suffix + ".tmp")
        tmp_js.write_text(new_js_text, encoding="utf-8")
        tmp_js.replace(JS)
    except Exception:
        if pool_backup is None:
            POOL.unlink(missing_ok=True)
        else:
            POOL.write_bytes(pool_backup)
        if state_backup is None:
            PRUNED.unlink(missing_ok=True)
        else:
            PRUNED.write_bytes(state_backup)
        JS.write_bytes(js_backup)
        raise

    print(f"历史池 {len(data['nodes'])} 个，连续失败淘汰 {removed} 个"
          + ("" if count_failures else "，本轮订阅整体异常，暂停累计失败"))
    print("软删除生命周期：恢复 %(restored)d | 旧实体到期 %(pool_purged)d | "
          "墓碑退出 %(tombstones_purged)d" % lifecycle)
    return data


def remove_pool_entry(identifier, allow=False):
    """按指纹前缀或精确名称删除，同时持久记录该链路的排除状态。"""
    with LOCK.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("本轮维护正在执行，结束后可更新历史池排除项") from exc
        pool = load_pool()
        excluded = set(pool.get("excluded_fingerprints", []))
        if allow:
            matches = [fp for fp in excluded if len(identifier) >= 8 and fp.startswith(identifier)]
            if len(matches) != 1:
                raise RuntimeError("请从「历史池」列表指定唯一的排除指纹")
            fp = matches[0]
            pool["excluded_fingerprints"] = sorted(excluded - {fp})
            pool["updated_at"] = now_iso()
            save_pool(pool)
            print(f"已解除 {fp[:16]} 的排除。再次达到入库条件后可重新收录。")
            return
        entries = pool_entries(pool)
        matches = [fp for fp, entry in entries.items()
                   if (len(identifier) >= 8 and fp.startswith(identifier)) or entry["name"] == identifier]
        if len(matches) != 1:
            raise RuntimeError("请从「历史池」列表指定唯一的节点指纹")
        fp = matches[0]
        pool["nodes"] = [entry for key, entry in entries.items() if key != fp]
        pool["excluded_fingerprints"] = sorted(excluded | {fp})
        pool["updated_at"] = now_iso()
        # 当前订阅本身仍可使用此节点。仅移除作为历史补位注入的缓存。
        current = {fingerprint(p) for p in yaml_proxies(REMOTE)}
        if JS.is_file() and fp not in current:
            script = JS.read_text(encoding="utf-8")
            pattern = r"(/\* BEGIN AUTO POOL PROXIES \*/\s*var POOL_PROXIES = )(.*?)(;\s*/\* END AUTO POOL PROXIES \*/)"
            def rewrite(match):
                retained = [p for p in json.loads(match[2]) if fingerprint(p) != fp]
                return match[1] + json.dumps(retained, ensure_ascii=False, indent=2) + match[3]
            updated, count = re.subn(pattern, rewrite, script, count=1, flags=re.S)
            if count != 1:
                raise RuntimeError("无法定位增强脚本的历史补位区块")
            validate_js_text(updated)
            temporary = JS.with_suffix(".js.pool-new")
            temporary.write_text(updated, encoding="utf-8")
            save_pool(pool)
            temporary.replace(JS)
        else:
            save_pool(pool)
        print(f"已移除并排除历史节点 {fp[:16]}。运行配置会在下次维护时刷新。")


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--runtime", required=True)
    p.add_argument("--subscription", required=True)
    p.add_argument("--keep-names", help="JSON 数组文件：当前手动选中的具体节点名")
    p.add_argument("--out", required=True)
    u = sub.add_parser("update-pool")
    u.add_argument("--config", required=True)
    u.add_argument("--map", required=True)
    u.add_argument("--source-config", required=True)
    sub.add_parser("status")
    remove = sub.add_parser("remove")
    remove.add_argument("node")
    allow = sub.add_parser("allow")
    allow.add_argument("node")
    args = parser.parse_args()

    if args.cmd == "plan":
        keep = (json.loads(Path(args.keep_names).read_text(encoding="utf-8"))
                if args.keep_names else [])
        plan = build_plan(args.runtime, args.subscription, keep_names=keep)
        Path(args.out).write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        print(f"隔离候选 {len(plan['proxies'])} 个，正式配置目标 {plan['target']} 个")
    elif args.cmd == "update-pool":
        update_pool(args.config, args.map, args.source_config)
    elif args.cmd in {"remove", "allow"}:
        remove_pool_entry(args.node, allow=args.cmd == "allow")
    else:
        pool = load_pool()
        entries = pool_entries(pool)
        print(f"本机历史池 {len(entries)} 个，手动排除 {len(pool.get('excluded_fingerprints', []))} 个")
        for fp, entry in entries.items():
            delay = entry.get("delay_ms")
            latency = f"{delay} ms" if delay else "待测延迟"
            print(f"  {fp[:16]}  {entry['name']}  {latency}  连续失败 {entry.get('consecutive_failures', 0)}")
        for fp in pool.get("excluded_fingerprints", []):
            print(f"  {fp[:16]}  已排除")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc))
