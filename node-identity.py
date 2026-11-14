#!/usr/bin/env python3
"""按「实际链路」识别节点，并维护可用节点池。

背景：上游订阅 动态订阅每次请求返回不同的 IP/端口，节点名 订阅节点N 只是
槽位，同名不等于同一节点、不同名也可能是同一实体。所以这里：
  * 指纹 = 归一化后的链路字段（server/port/type/uuid/servername/ws-opts/headers...），
    **不含 name**；
  * 节点池保存验证通过节点的「完整配置实体」，而不只是名字；
  * 订阅更新时做「旧可用实体 + 新订阅实体」合并去重，旧实体优先保留原名
    （用户手动选中的名字因此不会指向另一个实体），新订阅里同名不同实体的改别名。
  * 软删除生命周期由成功完整维护推进：30 天且至少 4 次维护未恢复，才从池里
    清除完整实体；精简指纹墓碑在原订阅连续 30 天不再出现后退出。
  * 容量：每轮候选 = 本版订阅全部实体（服务端可调，不假设固定数）+
    按剩余额度补回的历史池实体；最终实体总数受 max_total_proxies 硬顶约束
    （默认 50，可在必需参数源里配置）。可用实体数允许超过单批订阅数，
    但客户端列表不会随订阅批次一直涨。

用法：
  node-identity.py plan --runtime <运行yaml> --subscription <新订阅yaml> --out <plan.json>
  node-identity.py update-pool --config <最终运行yaml> --map <node-country-map.json>
  node-identity.py status
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

W = Path(__file__).resolve().parent
POOL = W / "node-pool.json"
D = Path.home() / "Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"
REMOTE = D / "profiles/YOUR_PROFILE_UID.yaml"
JS = D / "profiles/spuLGeytsVh4.js"
PRUNED = Path.home() / ".local/share/clash-guard-state/pruned-nodes.json"
POOL_LIMIT = 20               # 合并时最多复用多少个历史可用实体，控制探测规模
POOL_TTL = 7 * 24 * 3600        # 超过 7 天没验证通过的活跃实体不再进入候选
QUARANTINE_TTL = 30 * 24 * 3600 # 软删除隔离期：30 天内仍可被带回维护重测
QUARANTINE_LIMIT = 12           # 每轮最多带回多少个隔离实体，控制探测规模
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
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        raise RuntimeError("node-pool.json 结构异常，拒绝按空池覆盖")
    return data


def save_pool(data):
    tmp = POOL.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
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


def update_pruned_lifecycle(qualified_proxies, pool_before, now=None):
    """在一次成功完整维护后推进软删除生命周期。

    阶段一：软删除满 30 天且累计 4 次成功维护仍未恢复，才从节点池清除完整实体。
    阶段二：精简指纹墓碑继续阻止旧订阅复活；原订阅连续 30 天不再出现才清除。
    返回 (要保留的历史池条目, 生命周期统计)。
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

    # 未到物理淘汰门槛的软删除实体继续留池供下次隔离重测；已恢复实体由本轮结果重建。
    blocked_from_pool = physical_purged_fps | tombstone_purged_fps
    keep_pool = []
    for entry in pool_before.get("nodes", []):
        proxy = entry.get("proxy") if isinstance(entry, dict) else None
        if not isinstance(proxy, dict):
            continue
        fp = fingerprint(proxy)
        if fp in qualified_fps or fp in blocked_from_pool:
            continue
        if any(r.get("fingerprint") == fp for r in kept_records):
            keep_pool.append(entry)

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

    return keep_pool, state, new_js_text, {
        "restored": len(restored_fps),
        "pool_purged": len(physical_purged_fps),
        "tombstones_purged": len(tombstone_purged_fps),
        "retained_for_retest": len(keep_pool),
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


def candidate_budget(subscription_count):
    """订阅数由服务端决定，不假设固定值（35 只是当前这一批的数量）。

    最终实体总数硬顶：候选 = 本版订阅（最多 cap 个）+ 历史池（补足剩余额度）。
    订阅本身超过硬顶时不再补历史池，由 build_plan 按订阅顺序保留前 cap 个。
    返回 (活跃名额, 隔离名额, 硬顶, 预计候选数, 是否触发裁剪)。
    """
    cap = candidate_cap()
    sub_kept = min(int(subscription_count), cap)
    budget = max(0, cap - sub_kept)
    active = min(POOL_LIMIT, budget * 2 // 3)
    quarantine = min(QUARANTINE_LIMIT, budget - active)
    estimate = sub_kept + active + quarantine
    raw = int(subscription_count) + POOL_LIMIT + QUARANTINE_LIMIT
    return active, quarantine, cap, estimate, raw > cap


def live_pool_nodes(pool, now=None, active_limit=None, quarantine_limit=None):
    """活跃实体 + 软删除隔离待重测实体，分类以完整指纹墓碑为准。

    不能依赖历史池条目里的 quarantined 标志：旧数据没有该字段，生产池中 11 个
    软删除实体因此曾被误当活跃节点，继续受 7 天 TTL 和 20 个名额限制。
    """
    now = now or time.time()
    pruned_fps = {fingerprint(p) for p in pruned_defs()}
    active, quarantine = [], []
    for raw in pool.get("nodes", []):
        if not isinstance(raw, dict) or not isinstance(raw.get("proxy"), dict):
            continue
        n = dict(raw)
        is_quarantined = fingerprint(n["proxy"]) in pruned_fps
        n["quarantined"] = is_quarantined
        window = QUARANTINE_TTL if is_quarantined else POOL_TTL
        if now - (n.get("last_verified_at") or 0) > window:
            continue
        (quarantine if is_quarantined else active).append(n)
    active.sort(key=lambda n: n.get("last_verified_at") or 0, reverse=True)
    quarantine.sort(key=lambda n: n.get("last_verified_at") or 0, reverse=True)
    return (active[:active_limit if active_limit is not None else POOL_LIMIT] +
            quarantine[:quarantine_limit if quarantine_limit is not None else QUARANTINE_LIMIT])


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
    """旧可用实体 + 新订阅实体，按链路指纹去重，生成完整 proxies 列表。

    只复用「池里验证通过」的实体，不把运行配置中已知不可用的节点带进来；
    另外强制保留当前手动选中的具体节点实体（即使它没通过最近一次验证）。
    """
    pool = load_pool()
    subscription = yaml_proxies(subscription_path)
    active_limit, quarantine_limit, cap, estimate, over_cap = candidate_budget(
        len(subscription))
    wanted = set(keep_names or ())
    runtime = yaml_proxies(runtime_path) if wanted else []
    all_names = ({str(p.get("name")) for p in (runtime + subscription)}
                 | {str(n.get("proxy", {}).get("name")) for n in pool.get("nodes", [])})

    kept, kept_fps = [], {}
    # 1) 当前手动选中的具体节点：原名绝对优先，保证用户选的名字不换实体
    for proxy in runtime:
        name = str(proxy.get("name"))
        if name not in wanted:
            continue
        fp = fingerprint(proxy)
        if fp not in kept_fps:
            kept_fps[fp] = name
            kept.append(dict(proxy))
    # 2) 池里最近验证通过的实体补回来；名字撞车时让池实体改别名。
    # live_pool_nodes 已对活跃/隔离分别限额，这里不能再用总数 POOL_LIMIT 截断，
    # 否则排在活跃节点后的隔离实体仍然永远进不了重测候选。
    for entry in live_pool_nodes(pool, active_limit=active_limit,
                                 quarantine_limit=quarantine_limit):
        proxy = dict(entry["proxy"])
        fp = fingerprint(proxy)
        if fp in kept_fps:
            continue
        used = {str(p.get("name")) for p in kept}
        name = str(proxy.get("name"))
        if name in used:
            name = alias_for(name, used, all_names, proxy)
            proxy["name"] = name
        kept_fps[fp] = name
        kept.append(proxy)

    used = {str(p.get("name")) for p in kept}
    merged = list(kept)
    new_nodes, renamed, duplicates = [], {}, []
    # 3) 新订阅节点：同指纹复用旧实体；同名不同实体改别名；其余原样加入
    for proxy in subscription:
        fp = fingerprint(proxy)
        if fp in kept_fps:
            duplicates.append({"name": proxy.get("name"), "reuse": kept_fps[fp]})
            continue
        item = dict(proxy)
        name = str(item.get("name", ""))
        if name in used:
            new_name = alias_for(name, used, all_names, item)
            renamed[name] = new_name
            item["name"] = new_name
            name = new_name
        used.add(name)
        kept_fps[fp] = name
        merged.append(item)
        new_nodes.append(name)

    # 4) 硬顶裁剪：手动选中 > 本版订阅（池里已验证过的优先）> 历史池。
    # 同级按 server:port 排序，保证订阅换批、多轮更新时名单稳定不抖动；
    # 订阅本身超过硬顶时按订阅原顺序保留前 cap 个，历史池一个都不补。
    sub_fps = {fingerprint(p) for p in subscription}
    pool_fps = {fingerprint(n["proxy"]) for n in pool.get("nodes", [])
                if isinstance(n, dict) and isinstance(n.get("proxy"), dict)}
    wanted_fps = {fingerprint(p) for p in runtime
                  if str(p.get("name")) in wanted}

    def rank(item):
        fp = fingerprint(item)
        if fp in wanted_fps:
            priority = 0
        elif fp in sub_fps:
            priority = 1 if fp in pool_fps else 2
        else:
            priority = 3
        return (priority, str(item.get("server", "")).lower(),
                int(item.get("port") or 0), fp)

    ranked = sorted(merged, key=rank)
    dropped = ranked[cap:]
    merged = ranked[:cap]
    subscription_dropped = sum(1 for p in dropped if fingerprint(p) in sub_fps)

    plan = {
        "generated_at": now_iso(),
        "proxies": merged,
        "selector_names": SELECTORS,
        "stats": {
            "kept_old_total": len(kept),
            "keep_names": sorted(wanted),
            "subscription_proxies": len(subscription),
            "max_total_proxies": cap,
            "candidate_estimate": estimate,
            "cap_triggered": over_cap,
            "pool_budget": {"active": active_limit, "quarantine": quarantine_limit},
            "reused_by_fingerprint": len(duplicates),
            "renamed": renamed,
            "new_nodes": new_nodes,
            "merged_total": len(merged),
            "capped_dropped": len(dropped),
            "subscription_dropped": subscription_dropped,
        },
    }
    return plan


def update_pool(config_path, map_path):
    """事务成功后调用：更新合格池，并推进软删除的两阶段生命周期。"""
    m = json.loads(Path(map_path).read_text(encoding="utf-8"))
    qualified = {}
    for r in m.get("results", []):
        if r.get("qualified"):
            fp = r.get("fingerprint")
            if not fp:
                raise SystemExit("探测结果缺少实体指纹，拒绝按名字更新节点池")
            locs = [s.get("loc") for s in r.get("samples", []) if s and s.get("loc")]
            colos = [s.get("colo") for s in r.get("samples", []) if s and s.get("colo")]
            qualified[str(r["name"])] = {
                "fingerprint": fp,
                "loc": locs[0] if locs else None,
                "colo": colos[0] if colos else None,
            }
    if not qualified:
        raise SystemExit("没有合格节点，拒绝清空节点池")

    proxies = yaml_proxies(config_path)
    now = time.time()
    nodes, seen = [], set()
    qualified_proxies = []
    for proxy in proxies:
        name = str(proxy.get("name"))
        if name not in qualified:
            continue
        fp = fingerprint(proxy)
        verified = qualified[name]
        if fp != verified["fingerprint"]:
            raise SystemExit("合格节点实体指纹已变化，拒绝按名字写入节点池: " + name)
        if fp in seen:
            continue
        seen.add(fp)
        qualified_proxies.append(proxy)
        loc, colo = verified["loc"], verified["colo"]
        nodes.append({
            "name": name,
            "fingerprint": fp[:16],
            "proxy": proxy,
            "last_verified_at": now,
            "verified_at_text": now_iso(),
            "loc": loc,
            "colo": colo,
        })
    if not nodes:
        raise SystemExit("最终配置里找不到任何合格节点，节点池未改动")

    pool_before = load_pool()
    pool_backup = POOL.read_bytes() if POOL.exists() else None
    state_backup = PRUNED.read_bytes() if PRUNED.exists() else None
    js_backup = JS.read_bytes()
    try:
        retained, state, new_js_text, lifecycle = update_pruned_lifecycle(
            qualified_proxies, pool_before, now=now)
        validate_js_text(new_js_text)
        for entry in retained:
            proxy = entry.get("proxy") or {}
            fp = fingerprint(proxy)
            if fp in seen:
                continue
            seen.add(fp)
            nodes.append(entry)
        data = {"updated_at": now_iso(), "limit": POOL_LIMIT,
                "ttl_seconds": POOL_TTL, "source": str(Path(map_path).name),
                "lifecycle": {
                    "soft_deleted_entity_retention_days": PURGE_AFTER_DAYS,
                    "minimum_successful_maintenances": PURGE_AFTER_MAINTENANCES,
                    "tombstone_absent_days": TOMBSTONE_ABSENT_DAYS,
                },
                "nodes": nodes}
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

    print("节点池已更新: %d 个本轮合格 + %d 个软删除待重测 = %d 个实体 -> %s" %
          (len(qualified_proxies), len(retained), len(nodes), POOL))
    print("软删除生命周期: 恢复 %(restored)d | 物理淘汰 %(pool_purged)d | "
          "墓碑退出 %(tombstones_purged)d | 留待重测 %(retained_for_retest)d" % lifecycle)
    for n in nodes:
        print("  %-20s %-4s %s:%s" % (n["name"], n.get("loc") or "?",
                                      n["proxy"].get("server"), n["proxy"].get("port")))
    return data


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
    sub.add_parser("status")
    args = parser.parse_args()

    if args.cmd == "plan":
        keep = (json.loads(Path(args.keep_names).read_text(encoding="utf-8"))
                if args.keep_names else [])
        plan = build_plan(args.runtime, args.subscription, keep_names=keep)
        Path(args.out).write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        s = plan["stats"]
        print("合并计划: 保留旧可用实体 %d（含手动选中 %s） + 新订阅新增 %d -> 共 %d 个实体" % (
            s["kept_old_total"], s["keep_names"] or "无", len(s["new_nodes"]),
            s["merged_total"]))
        print("  同指纹复用旧实体: %d | 同名不同实体改名: %s" % (
            s["reused_by_fingerprint"], s["renamed"] or "无"))
        print("  容量硬顶 %d | 本版订阅 %d 全收（超限按订阅顺序保留）| 历史池额度 活跃 %d + 隔离 %d" % (
            s["max_total_proxies"], s["subscription_proxies"],
            s["pool_budget"]["active"], s["pool_budget"]["quarantine"]))
        print("  最终实体 %d（裁剪丢弃 %d，其中订阅节点 %d）" % (
            s["merged_total"], s["capped_dropped"], s["subscription_dropped"]))
        print("  已写入:", args.out)
    elif args.cmd == "update-pool":
        update_pool(args.config, args.map)
    else:
        pool = load_pool()
        print(json.dumps({"path": str(POOL), "updated_at": pool.get("updated_at"),
                          "count": len(pool.get("nodes", []))}, ensure_ascii=False, indent=2))
        for n in live_pool_nodes(pool):
            print("  %-20s %-4s %s:%s  %s" % (
                n["name"], n.get("loc") or "?", n["proxy"].get("server"),
                n["proxy"].get("port"), n.get("verified_at_text")))
        print("  指纹字段不含 name；同名不同实体会分别保留")


if __name__ == "__main__":
    main()
