#!/usr/bin/env python3
"""增强脚本（Script profile）运行时自检 —— 只读，不修改任何配置。

用途：改动注入逻辑、更新订阅、或怀疑「🚦 智能出口」消失时跑一次。

为什么需要它：`node --check` 只能查语法。像 `NODE_LABELS` 未定义这类问题
语法完全合法，只有真正执行 `main()` 才会抛 ReferenceError，进而让 Clash Verge
回退订阅原生配置、自建策略组全部消失（2026-11-13 事故）。本脚本用 node vm
真实执行一次 `main()`，断言注入变量齐全、结果可序列化、智能出口组存在。

退出码 0 = 健康；非 0 = 不健康，应停止维护事务并排查。
用法：
  verify-enhancement-script.py                     # 自动定位 JS 与当前订阅
  verify-enhancement-script.py --js <path>          # 指定待测 JS（可测临时副本）
  verify-enhancement-script.py --subscription <path>
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = Path.home()
D = HOME / "Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"
W = HOME / ".local/share/clash-guard"
PROFILES = D / "profiles.yaml"
COUNTRY_BEGIN = "/* BEGIN AUTO COUNTRY GROUPS */"
REQUIRED_VARS = ("MAX_TOTAL_PROXIES", "COUNTRY_GROUPS", "NODE_LABELS",
                 "DEFAULT_GROUP", "SMART_GROUP")

NODE_SNIPPET = r'''
const vm = require('vm'), fs = require('fs');
// node -e 时 argv = [node可执行文件, 用户参数1, 用户参数2, ...]，故从 1 开始取。
const [jsPath, cfgPath, profile] = process.argv.slice(1);
let result;
try {
  const code = fs.readFileSync(jsPath, 'utf8');
  const config = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
  const sandbox = { console }; vm.createContext(sandbox);
  vm.runInContext(code, sandbox, { timeout: 15000 });
  const out = sandbox.main(config, profile);
  const names = (out['proxy-groups'] || []).map(g => g && g.name).filter(Boolean);
  const missing = ['MAX_TOTAL_PROXIES','COUNTRY_GROUPS','NODE_LABELS',
                   'DEFAULT_GROUP','SMART_GROUP']
                  .filter(v => typeof sandbox[v] === 'undefined');
  let serializable = true;
  try { JSON.stringify(out); } catch (e) { serializable = false; }
  result = { ok: true, missing: missing, names: names,
             proxies: (out.proxies || []).length, rules: (out.rules || []).length,
             serializable: serializable };
} catch (e) {
  result = { ok: false,
             error: (e && e.name ? e.name + ': ' : '') +
                    (e && e.message ? e.message : String(e)) };
}
process.stdout.write(JSON.stringify(result));
'''


def find_node():
    candidates = [os.environ.get("NODE"), shutil.which("node"),
                  str(HOME / ".local/bin/node"), "/opt/homebrew/bin/node",
                  "/usr/local/bin/node", "/usr/bin/node"]
    for pattern in (".nvm/versions/node/*/bin/node",
                    ".volta/tools/image/node/*/bin/node",
                    ".workbuddy/binaries/node/versions/*/bin/node"):
        try:
            candidates += [str(p) for p in sorted(HOME.glob(pattern), reverse=True)]
        except OSError:
            pass
    return next((p for p in candidates
                 if p and Path(p).is_file() and os.access(p, os.X_OK)), None)


def profile_items():
    """从 profiles.yaml 读出 (uid, type, file)；用 ruby 解析，避免依赖 PyYAML。"""
    script = ('require "yaml";require "json";d=YAML.load_file(ARGV[0]);'
              'print JSON.generate({"current"=>d["current"],"items"=>d["items"]||[]})')
    out = subprocess.check_output(["ruby", "-e", script, str(PROFILES)],
                                  text=True, timeout=30)
    return json.loads(out)


def locate(js_arg, sub_arg):
    meta = profile_items()
    items = meta.get("items") or []
    if js_arg:
        js = Path(js_arg)
    else:
        hits = []
        for it in items:
            if it.get("type") != "script":
                continue
            p = D / "profiles" / str(it.get("file") or "")
            if not p.is_file():
                continue
            if COUNTRY_BEGIN in p.read_text(encoding="utf-8", errors="ignore"):
                hits.append(p)
        if len(hits) != 1:
            raise RuntimeError("无法唯一定位增强脚本（命中 %d 个），请用 --js 指定" % len(hits))
        js = hits[0]
    if sub_arg:
        sub = Path(sub_arg)
    else:
        cur = meta.get("current")
        hit = next((it for it in items if it.get("uid") == cur), None)
        if not hit:
            raise RuntimeError("profiles.yaml 找不到 current 对应的订阅条目")
        sub = D / "profiles" / str(hit.get("file") or "")
    if not js.is_file() or not sub.is_file():
        raise RuntimeError("文件不存在: js=%s subscription=%s" % (js, sub))
    return js, sub, str(meta.get("current") or "profile")


def yaml_to_json(src, dst):
    script = 'require "yaml";require "json";print JSON.generate(YAML.load_file(ARGV[0]))'
    with dst.open("w", encoding="utf-8") as fh:
        subprocess.run(["ruby", "-e", script, str(src)], stdout=fh,
                       check=True, timeout=60)


def main():
    ap = argparse.ArgumentParser(description="增强脚本运行时自检（只读）")
    ap.add_argument("--js", help="待测 JS 路径（默认自动定位）")
    ap.add_argument("--subscription", help="订阅 YAML 路径（默认取 current）")
    args = ap.parse_args()

    try:
        node = find_node()
        if not node:
            raise RuntimeError("找不到 node，无法做运行时自检")
        js, sub, profile = locate(args.js, args.subscription)
        smart = "🚦 智能出口"
        cfg = W / "country-groups.json"
        if cfg.is_file():
            smart = (json.loads(cfg.read_text(encoding="utf-8")).get("smart_group")
                     or smart)

        with tempfile.TemporaryDirectory(prefix="clash-js-verify-") as td:
            cfg_json = Path(td) / "subscription.json"
            yaml_to_json(sub, cfg_json)
            proc = subprocess.run([node, "-e", NODE_SNIPPET, str(js),
                                   str(cfg_json), profile],
                                  capture_output=True, text=True, timeout=60)
        raw = (proc.stdout or "").strip()
        if not raw:
            raise RuntimeError("node 无输出: " + (proc.stderr or "")[-400:])
        result = json.loads(raw)
        if not result.get("ok"):
            raise RuntimeError("main() 执行失败: " + str(result.get("error")))
        missing = result.get("missing") or []
        if missing:
            raise RuntimeError("注入变量未定义: " + ", ".join(missing))
        if not result.get("serializable"):
            raise RuntimeError("main() 返回值不可序列化")
        names = result.get("names") or []
        if smart not in names:
            raise RuntimeError("产出缺少「%s」组（共 %d 组）" % (smart, len(names)))
        if (result.get("proxies") or 0) < 1:
            raise RuntimeError("产出节点数为 0")

        print("自检通过")
        print("  JS: %s" % js.name)
        print("  订阅: %s" % sub.name)
        print("  变量: %d/%d 已定义" % (len(REQUIRED_VARS), len(REQUIRED_VARS)))
        print("  产出: %d 节点 / %d 策略组 / %d 规则" %
              (result["proxies"], len(names), result.get("rules") or 0))
        print("  含「%s」: 是" % smart)
        return 0
    except Exception as exc:
        print("自检失败: %s" % exc, file=sys.stderr)
        print("  请勿继续维护事务；对照 CHANGELOG 的故障记录排查。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
