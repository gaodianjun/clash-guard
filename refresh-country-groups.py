#!/usr/bin/env python3
"""用 node-country-map.json 的实测结果刷新国家分组，并可一键应用到运行配置。

用法：
  python3 refresh-country-groups.py           # 只更新 country-groups.json + JS 扩展常量
  python3 refresh-country-groups.py --apply   # 额外重建运行配置、校验并重载内核
  python3 refresh-country-groups.py --apply --from <备份.yaml>  # 从指定基线重建

入组门槛（2026-11-09 补强）：
  · 节点必须有 loc（出口可达）；
  · switch_ok=True（三个 selector 都切到了该节点）；
  · chain_verified=True（至少一次实测连接确实经过该节点）；
  · 单次探测出现多个 loc 的节点一律隔离，不归入任何组。
  以上任一不满足都不建组。若所有组都为空则中止，不改动任何配置。

2026-11-10 调整：
  · 新增「🚦 智能出口」作为三个入口的默认目标：优先美国，美国不可用自动落全局兜底。
  · 尊重用户手动选择：只要当前 selected 指向配置里真实存在的组或节点，一律原样保留，
    包括用户手动切换的「♻️ 自动选择」「🔯 故障转移」或某个具体节点。
  · 仅当选择指向已失效/不存在的名字时，才修正为智能出口。

出口漂移或订阅更新后的完整流程：
  python3 probe-nodes-rolling.py && python3 refresh-country-groups.py --apply
"""
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from clash_guard_profile import active_profile

W = Path(__file__).parent
HOME = Path.home()
D = HOME / "Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"
_, JS, _ = active_profile()
RUNTIME = D / "clash-verge.yaml"
MIHOMO = "/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo"
SRC = W / "node-country-map.json"
OUT = W / "country-groups.json"
LOCK = W / ".safe-country-update.lock"
STAGING = W / "state/maintenance"
SELECTORS = ["🚀 节点选择", "🐟 漏网之鱼", "☁️ CloudFlareCDN"]
SMART_GROUP = "🚦 智能出口"
US_GROUP = "🇺🇸 美国优选"


def capacity_cap():
    """节点总数硬顶，读必需参数源；与 node-identity.py / worker 同口径。"""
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

# 统一展示名：地区（实测出口）+ 物理入口（server:port）。
# 订阅原名只是槽位、#n1 别名没有辨识度，两者都不再出现在客户端 UI。
def region_names(groups):
    return {group["loc"]: group["name"].removesuffix("优选") for group in groups}


def endpoint_key(proxy):
    """实体唯一键：只由物理链路决定，Ruby / JS 都能从 proxy 自身算出来。"""
    return "%s:%s" % (str(proxy.get("server", "?")).lower(),
                      proxy.get("port", "?"))


def load_socket():
    for line in (D / "config.yaml").read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("external-controller-unix:"):
            return line.split(":", 1)[1].strip()
    raise SystemExit("找不到 external-controller-unix")


def find_node():
    """launchd 的 PATH 只有 /usr/bin:/bin，node 不在其中。

    2026-11-10 事故：守护由 launchd 唤起时 `node --check` 抛
    FileNotFoundError，导致整个安全维护事务失败并回滚、国家组没恢复。
    这里改为主动定位绝对路径；找不到就降级跳过校验，绝不让事务回滚。
    """
    candidates = [shutil.which("node")]
    for pattern in (".local/bin/node",
                    ".nvm/versions/node/*/bin/node",
                    ".volta/tools/image/node/*/bin/node"):
        try:
            candidates.extend(str(p) for p in sorted(HOME.glob(pattern), reverse=True))
        except OSError:
            pass
    candidates.extend(["/opt/homebrew/bin/node", "/usr/local/bin/node", "/usr/bin/node"])
    for item in candidates:
        if item and Path(item).is_file() and os.access(item, os.X_OK):
            return item
    return None


def check_js_syntax():
    """尽力校验生成的 JS；node 不可用时用结构校验兜底，不阻断事务。"""
    text = JS.read_text(encoding="utf-8")
    begin = text.count("/* BEGIN AUTO COUNTRY GROUPS */")
    end = text.count("/* END AUTO COUNTRY GROUPS */")
    if begin != 1 or end != 1:
        raise SystemExit("JS 扩展的 AUTO COUNTRY GROUPS 标记数量异常")
    p_begin = text.count("/* BEGIN AUTO POOL PROXIES */")
    p_end = text.count("/* END AUTO POOL PROXIES */")
    if p_begin != 1 or p_end != 1:
        raise SystemExit("JS 扩展的 AUTO POOL PROXIES 标记数量异常")
    d_begin = text.count("/* BEGIN AUTO PRUNED PROXIES */")
    d_end = text.count("/* END AUTO PRUNED PROXIES */")
    if d_begin != 1 or d_end != 1:
        raise SystemExit("JS 扩展的 AUTO PRUNED PROXIES 标记数量异常")
    node = find_node()
    if not node:
        print("  JS 语法校验: 未找到 node，已做结构校验（固定模板 + JSON 常量，安全）")
        return
    subprocess.run([node, "--check", str(JS)], check=True)
    print("  JS 语法校验 OK (%s)" % node)


def config_names(path):
    """从候选配置里取出所有真实存在的节点名与策略组名，作为有效选择集合。"""
    ruby = (
        'c=YAML.load_file(ARGV[0]);'
        'puts JSON.generate('
        '((c["proxies"]||[]).map{|p| p.is_a?(Hash) ? p["name"] : p}) + '
        '((c["proxy-groups"]||[]).map{|g| g["name"]}))'
    )
    out = subprocess.check_output(
        ["ruby", "-ryaml", "-rjson", "-e", ruby, str(path)], text=True)
    return set(json.loads(out))


def filter_base(base_path, verified, out_path):
    """只把本轮严格验证通过的节点写进最终运行配置。

    不可达 / 跨国家漂移 / 无链证的节点既不进 proxies，也不被任何组引用。
    节点实体本身保存在 node-pool.json，若下次仍可用会被复用。
    """
    names_file = STAGING / "clash-country-valid-names.json"
    names_file.write_text(json.dumps(sorted(verified), ensure_ascii=False),
                          encoding="utf-8")
    ruby_filter = r'''
require "yaml"; require "json"
c = YAML.load_file(ARGV[0])
valid = JSON.parse(File.read(ARGV[1]))
original = (c["proxies"] || []).map { |p| p["name"] }
c["proxies"] = (c["proxies"] || []).select { |p| valid.include?(p["name"]) }
(c["proxy-groups"] || []).each do |g|
  next unless g["proxies"].is_a?(Array)
  g["proxies"] = g["proxies"].reject { |n| original.include?(n) && !valid.include?(n) }
end
File.write(ARGV[2], c.to_yaml)
puts JSON.generate({"before" => original.size, "after" => c["proxies"].size})
'''
    return json.loads(subprocess.check_output(
        ["ruby", "-e", ruby_filter, str(base_path), str(names_file), str(out_path)],
        text=True).strip().splitlines()[-1])


def fix_selected(text, valid, default):
    """仅原位修正目标 selector；保留 selected 块内其他用户/订阅选择项。"""
    changes = []
    for selector in SELECTORS:
        pattern = (r"(- name: " + re.escape(selector) +
                   r"\n\s+now: )([^\n]+)")
        match = re.search(pattern, text)
        old = match.group(2) if match else None
        if old in valid:
            continue
        if match:
            text = re.sub(pattern, lambda m: m.group(1) + default, text, count=1)
            changes.append(f"{selector}: {old} -> {default}")
        else:
            changes.append(f"{selector}: 缺失（未擅自重建 selected 块）")
    direct_pattern = r"(- name: 🎯 全球直连\n\s+now: )([^\n]+)"
    if re.search(direct_pattern, text):
        text = re.sub(direct_pattern, lambda m: m.group(1) + "DIRECT", text, count=1)
    return text, changes


def main():
    if not SRC.exists():
        raise SystemExit(f"缺少 {SRC}，请先跑 probe-nodes-rolling.py")
    m = json.loads(SRC.read_text(encoding="utf-8"))
    results = m.get("results", [])
    if results and not any("chain_verified" in r for r in results):
        raise SystemExit("node-country-map.json 是旧版数据（无链证），请先重跑探测")
    if results and any(not r.get("fingerprint") for r in results):
        raise SystemExit("node-country-map.json 缺少实体指纹，请先重跑探测")

    # 资格必须绑定到本轮实际探测的完整链路。探测完成后如果同名槽位已经
    # 换成另一个 server/port/TLS/WS 实体，新实体不能继承旧实体的合格结果。
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "node_identity_probe_guard", str(W / "node-identity.py"))
    identity_guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(identity_guard)
    verified_source = RUNTIME
    if "--from" in sys.argv:
        source_idx = sys.argv.index("--from")
        if source_idx + 1 >= len(sys.argv):
            raise SystemExit("--from 需要一个输入 yaml 路径")
        verified_source = Path(sys.argv[source_idx + 1])
    if not verified_source.exists():
        raise SystemExit("探测实体来源不存在: %s" % verified_source)
    source_defs = {p.get("name"): p for p in identity_guard.yaml_proxies(verified_source)
                   if isinstance(p, dict) and p.get("name")}
    identity_matched = {
        r["name"] for r in results
        if r.get("name") in source_defs
        and identity_guard.fingerprint(source_defs[r["name"]]) == r.get("fingerprint")
    }

    reliab = {}
    for r in results:
        ok = sum(1 for s in r["samples"] if s and s.get("loc"))
        reliab[r["name"]] = (ok, len(r["samples"]))

    def node_key(n):
        ok, total = reliab.get(n, (0, 0))
        num = int(re.search(r"\d+", n).group()) if re.search(r"\d+", n) else 0
        return (-ok, total, num)

    quarantine = {d["name"] for d in m.get("drifty", [])}
    expected_samples = int(m.get("samples_per_node") or 0)
    verified = {
        r["name"] for r in results
        if r.get("switch_ok")
        and r.get("chain_verified") is True
        and not r.get("drifty")
        and expected_samples > 0
        and len(r.get("samples") or []) == expected_samples
        and len(r.get("locs") or []) == expected_samples
        and len(set(r.get("locs") or [])) == 1
        and r["name"] in identity_matched
    }
    unverified = sorted(r["name"] for r in results
                        if r.get("loc") and r["name"] not in verified)
    verified_count = len(verified)
    if "selected_fingerprints" in m:
        selected = set(m["selected_fingerprints"])
        verified.intersection_update(r["name"] for r in results if r.get("fingerprint") in selected)
    identity_mismatched = sorted(r.get("name") for r in results
                                 if r.get("name") and r.get("name") not in identity_matched)
    if identity_mismatched:
        print("  实体指纹不匹配，拒绝继承探测资格: %s" % ", ".join(identity_mismatched))
    groups = []
    for g in m["groups"]:
        nodes = sorted([n for n in g["nodes"] if n in verified and n not in quarantine],
                       key=node_key)
        if nodes:
            groups.append({"name": g["group"], "loc": g["loc"], "nodes": nodes})

    print(f"实测 {len(results)} 节点 | 链证通过 {verified_count} | 最终选入 {len(verified)} | "
          f"跨国家隔离 {len(quarantine)} | 有出口但无链证 {len(unverified)}")
    for g in groups:
        print(f"  {g['name']:16s} {len(g['nodes']):2d} 个节点: {', '.join(g['nodes'])}")
    print(f"  未入组(链路未验证): {unverified or '无'}")
    if not groups:
        raise SystemExit("所有国家组都为空，已中止（配置未改动）。"
                         "请检查链证门槛或稍后重测。")

    # 生成统一展示名标签：key = server:port，value = 「地区 + 物理入口」。
    # 组里仍用探测时的内部名（供 filter_base / 旧数据兼容），最终配置由
    # apply-clash-optimization.rb 与 Script profile 按标签统一改名。
    regions = region_names(groups)
    labels = {}
    for group in groups:
        for name in group["nodes"]:
            endpoint = endpoint_key(source_defs[name])
            labels.setdefault(endpoint, f"{regions[group['loc']]} {endpoint}")
    print("  展示名标签 %d 个，样例: %s" % (
        len(labels), " | ".join(sorted(labels.values())[:3])))

    default = US_GROUP
    print(f"  美国优先: {'有可用成员' if any(g['loc'] == 'US' for g in groups) else '无可用成员'}"
          f" | 入口默认目标: {SMART_GROUP}")

    old_managed_names = set()
    if OUT.exists():
        try:
            previous = json.loads(OUT.read_text(encoding="utf-8"))
            old_managed_names.update(previous.get("managed_group_names") or [])
            old_managed_names.update(g.get("name") for g in previous.get("groups", [])
                                     if isinstance(g, dict) and g.get("name"))
        except Exception as exc:
            raise SystemExit("旧国家组状态损坏，拒绝丢失历史自建组身份: %s" % exc)
    managed_group_names = sorted(old_managed_names | {g["name"] for g in groups})
    OUT.write_text(json.dumps({
        "sampled_at": m.get("sampled_at"),
        "default_group": default,
        "smart_group": SMART_GROUP,
        "verified_only": "selected_fingerprints" in m,
        "managed_group_names": managed_group_names,
        "groups": groups,
        "labels": labels,
        "unreachable": m.get("unreachable", []),
        "quarantine": sorted(quarantine),
        "chain_unverified": unverified,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入 {OUT}")

    js = JS.read_text(encoding="utf-8")
    cap = capacity_cap()
    block = ("/* BEGIN AUTO COUNTRY GROUPS */\n"
             "var MAX_TOTAL_PROXIES = " + str(cap) + ";\n"
             "var USE_VERIFIED_POOL = " + json.dumps("selected_fingerprints" in m) + ";\n"
             "var COUNTRY_GROUPS = " +
             json.dumps(groups, ensure_ascii=False, indent=2) + ";\n"
             "var NODE_LABELS = " +
             json.dumps(labels, ensure_ascii=False, indent=2) + ";\n"
             "var DEFAULT_GROUP = " + json.dumps(default, ensure_ascii=False) + ";\n"
             "var SMART_GROUP = " + json.dumps(SMART_GROUP, ensure_ascii=False) + ";\n"
             "/* END AUTO COUNTRY GROUPS */")
    js2, n = re.subn(r"/\* BEGIN AUTO COUNTRY GROUPS \*/.*?/\* END AUTO COUNTRY GROUPS \*/",
                     lambda _: block, js, count=1, flags=re.S)
    if n != 1:
        raise SystemExit("JS 扩展里找不到 AUTO COUNTRY GROUPS 标记")

    # 只缓存本轮选入国家组且已经过指纹核对的节点定义。
    wanted = {name for group in groups for name in group["nodes"]}
    pool_proxies = [proxy for name, proxy in source_defs.items() if name in wanted]
    pool_block = ("/* BEGIN AUTO POOL PROXIES */\n"
                  "var POOL_PROXIES = " +
                  json.dumps(pool_proxies, ensure_ascii=False, indent=2) + ";\n"
                  "/* END AUTO POOL PROXIES */")
    js2, n = re.subn(r"/\* BEGIN AUTO POOL PROXIES \*/.*?/\* END AUTO POOL PROXIES \*/",
                     lambda _: pool_block, js2, count=1, flags=re.S)
    if n != 1:
        raise SystemExit("JS 扩展里找不到 AUTO POOL PROXIES 标记")

    JS.write_text(js2, encoding="utf-8")
    print(f"已注入 {JS}（国家组 {len(groups)} 组 / 实测实体 {len(pool_proxies)} 个）")
    check_js_syntax()

    if "--apply" not in sys.argv:
        print("\n只刷新了数据。要立即生效请加 --apply")
        return

    base = RUNTIME
    if "--from" in sys.argv:
        idx = sys.argv.index("--from")
        if idx + 1 >= len(sys.argv):
            raise SystemExit("--from 需要一个输入 yaml 路径")
        base = Path(sys.argv[idx + 1])
        if not base.exists():
            raise SystemExit(f"输入文件不存在: {base}")
    print(f"输入配置: {base}")

    # 只把本轮严格验证通过的节点写进最终运行配置：
    # 不可达、跨国家漂移、无链证的节点一律不进 proxies，也不被任何组引用。
    # 节点实体本身保存在 node-pool.json（若仍可用，下次订阅更新会复用）。
    STAGING.mkdir(mode=0o700, parents=True, exist_ok=True)
    filtered = STAGING / "clash-country-filtered-base.yaml"
    stat = filter_base(base, verified, filtered)
    print(f"只保留可用节点: {stat['before']} -> {stat['after']}（其余不写入运行配置）")
    if stat["after"] == 0:
        raise SystemExit("过滤后无可用节点，已中止（配置未改动）")
    base = filtered

    tmp = STAGING / "clash-country-final.yaml"
    subprocess.run(["ruby", str(W / "apply-clash-optimization.rb"),
                    str(base), str(tmp)], check=True)
    check = subprocess.run([MIHOMO, "-t", "-f", str(tmp), "-d", str(D)],
                           capture_output=True, text=True)
    tail = (check.stdout + check.stderr).strip().splitlines()[-3:]
    if "successful" not in (check.stdout + check.stderr):
        raise SystemExit("内核校验失败:\n" + "\n".join(tail))
    print("内核校验:", " | ".join(tail))
    shutil.copy(tmp, RUNTIME)
    print(f"已写回 {RUNTIME}")

    pf = D / "profiles.yaml"
    text = pf.read_text(encoding="utf-8")
    valid = config_names(tmp) | {"DIRECT", "REJECT"}
    text, changes = fix_selected(text, valid, SMART_GROUP)
    pf.write_text(text, encoding="utf-8")
    for c in changes or ["三个 selector 均已是有效选择，未改动（保留用户手动选择）"]:
        print(f"  profiles.yaml: {c}")

    sock = load_socket()
    r = subprocess.run(["curl", "-s", "-m", "15", "-o", "/dev/null", "-w", "%{http_code}",
                        "--unix-socket", sock, "-X", "PUT",
                        "-H", "Content-Type: application/json",
                        "-d", json.dumps({"path": str(RUNTIME)}, ensure_ascii=False),
                        "http://localhost/configs"], capture_output=True, text=True)
    print(f"重载内核 HTTP {r.stdout}")
    if r.stdout.strip() not in ("204", "200"):
        raise SystemExit("重载失败，请检查内核状态")


def _restore_snapshot(snapshot):
    for path, content in snapshot.items():
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)


def _run_main_with_lock():
    """独立直跑也必须与 safe/prune 共用一把锁并自带文件回滚。"""
    if os.environ.get("CLASH_REFRESH_PARENT_LOCK_HELD") == "1":
        return main()
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with LOCK.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("已有配置维护任务运行，本次刷新延后", file=sys.stderr)
            return 75
        pf = D / "profiles.yaml"
        targets = (OUT, JS, RUNTIME, pf)
        snapshot = {p: p.read_bytes() if p.exists() else None for p in targets}
        try:
            return main()
        except BaseException:
            _restore_snapshot(snapshot)
            # --apply 可能已把候选加载进内核；文件恢复后尽力重载旧运行配置。
            if "--apply" in sys.argv and RUNTIME.exists():
                try:
                    sock = load_socket()
                    subprocess.run([
                        "curl", "-s", "-m", "15", "-o", "/dev/null",
                        "--unix-socket", sock, "-X", "PUT",
                        "-H", "Content-Type: application/json", "-d",
                        json.dumps({"path": str(RUNTIME)}, ensure_ascii=False),
                        "http://localhost/configs"], check=False)
                except Exception as exc:
                    print("独立刷新文件已回滚，但旧配置重载未完成: %s" % exc,
                          file=sys.stderr)
            raise


if __name__ == "__main__":
    result = _run_main_with_lock()
    raise SystemExit(result if isinstance(result, int) else 0)
