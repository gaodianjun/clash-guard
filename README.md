# Clash Guard

**Clash Verge Rev 的订阅守护与节点池自动维护工具集。**

一套给 **Clash Verge Rev（macOS）** 用的订阅守护与节点池自动维护工具集。

它解决的是「订阅每次更新都会换一批节点 IP，自建策略组、地区分组和展示名随之失效」的问题：把节点探测、地区归类、策略组重建、死节点清理、配置热重载串成一条带备份和回滚的事务链路，由 macOS launchd 按需唤起，没有常驻进程。

## 包含什么

| 文件 | 作用 |
| --- | --- |
| `clash-guard-worker.py` | 一次性 worker：订阅变化 / 周期重测 / 失败重试三种触发，Clash 内核不在线时立即退出 |
| `safe-clash-country-update.py` | 事务主体：备份 → 隔离实例滚动探测 → 校验 → 提交或回滚；不覆盖手动选中的节点 |
| `refresh-country-groups.py` | 按实测出口国家重建分组，并把结果注入策略组增强脚本的 AUTO 区块 |
| `apply-clash-optimization.rb` | 离线把订阅配置转成带自建组、直连规则和 DNS 策略的运行配置 |
| `node-identity.py` | 节点身份归一化、历史池生命周期、JS 结构与语法的 fail-closed 校验 |
| `prune-dead-nodes.py` | 连续多轮 error 的节点软删除，含断网保护、组下限保护、事务式热重载 |
| `probe-all-nodes.py` / `probe-nodes-rolling.py` | 全量 / 滚动探测节点出口 |
| `clash-guard-ctl.sh` | 命令行入口：状态、日志、单次、维护、清理、演练、启停 |
| `clash-guard-registrar.swift` | 用 SMAppService 注册/注销后台项；必须装进签名过的 app bundle 才生效 |
| `build-registrar-app.sh` | 编译 registrar、组装并签名宿主 App、生成启动器、注册后台项 |
| `verify-enhancement-script.py` | 运行时自检：用 node vm 真跑一次 `main()`，抓 `node --check` 查不出的运行时错误 |
| `audit-secrets.py` | 零敏感审计：检查订阅地址/token、UUID、凭证、本机路径、私有 IP、运行时数据文件名 |
| `.githooks/pre-commit` | 提交前自动调用审计脚本，命中即阻断提交 |
| `CHANGELOG.md` | 升级维护记录、维护规范与事故复盘 |
| `templates/com.clashguard.agent.plist.example` | LaunchAgent 模板（`StartInterval` 默认 7200 秒） |
| `templates/profile-enhancement.template.js` | Clash Verge 的 Script profile 模板（逻辑保留，注入数据留空） |

## 快速开始

环境要求：macOS、Python 3、Ruby、Node.js、Clash Verge Rev（`verge-mihomo` 内核）。

```bash
git clone <仓库地址> clash-guard
cd clash-guard
./configure.sh                      # 从本机 profiles.yaml 读取当前订阅 profile 并写入占位符
cp config.example.json clash-guard-required-config.json
```

`configure.sh` 只做两件事：把源码里的 `YOUR_PROFILE_UID` 换成 `profiles.yaml` 里 `current:` 指向的真实 UID，把 plist 模板里的 `__HOME__` 换成本机主目录。**它不会联网，也不会动 Clash Verge 的任何现有配置。**

然后把文件部署到工作目录，并在 Clash Verge 里完成一次性配置：

```bash
mkdir -p "$HOME/.local/share/clash-guard"
cp ./*.py ./*.rb ./*.sh clash-guard-required-config.json "$HOME/.local/share/clash-guard/"
cp templates/profile-enhancement.template.js \
   "$HOME/Library/Application Support/io.github.clash-verge-rev.clash-verge-rev/profiles/profile-enhancement.js"
```

1. 在 Clash Verge 的 Profiles 页，给订阅绑定这个 `profile-enhancement.js` 作为 Script 扩展。
2. 运行 `./build-registrar-app.sh` 构建并注册后台项（见下节；普通 `launchctl bootstrap` 在部分 macOS 上会返回 `Bootstrap failed: 5`，所以走 SMAppService）。
3. 用 `./clash-guard-ctl.sh 自检` 确认增强脚本可用，`./clash-guard-ctl.sh 状态` 确认内核在线，再跑 `./clash-guard-ctl.sh 维护` 触发一次完整事务。

## 关于 `Clash守护定时.app`

**这个 .app 有用，而且不能删 —— 但它不是守护进程本体。**

- 它是 `LSUIElement` app（无 Dock 图标、无窗口），不常驻，只在执行 `register` / `unregister` / `status` 时被调起。
- bundle 里只有 4 个文件：`MacOS/registrar`（Swift 编译出的小程序）、`Library/LaunchAgents/com.clashguard.agent.plist`、`Info.plist`、签名文件。
- 真正干活的是 plist 里 `ProgramArguments` 指向的 `~/.local/share/background-launchers/...`，它唤起 `clash-guard-worker.py`，跑完即退。
- 但后台项的注册关系挂在 app bundle 上：`launchctl print gui/$(id -u)/com.clashguard.agent` 会显示 `managed_by = com.apple.xpc.ServiceManagement`。**删掉 .app，登录项就成了孤儿，下次登录 launchd 不再唤起 worker。**

`~/Library/LaunchAgents/` 下不需要也不应该放同名 plist。macOS 13+ 的 `SMAppService.agent(plistName:)` 要求 plist 位于 bundle 的 `Contents/Library/LaunchAgents/`，且 bundle 必须通过签名校验。

### 修改调度间隔

`StartInterval` 写在 bundle 内，而 `Contents/_CodeSignature/CodeResources` 记录了它的 hash。**只改 plist 不重签名会导致签名失效、注册被拒。** 完整流程：

```bash
APP="$HOME/Applications/Clash守护定时.app"
P="$APP/Contents/Library/LaunchAgents/com.clashguard.agent.plist"

# 1. 改间隔（示例：默认 2 小时 -> 1 小时）
/usr/bin/python3 - "$P" <<'PY'
import plistlib, sys
from pathlib import Path
p = Path(sys.argv[1]); d = plistlib.loads(p.read_bytes())
d["StartInterval"] = 3600
p.write_bytes(plistlib.dumps(d, fmt=plistlib.FMT_XML, sort_keys=False))
PY

# 2. 重新 ad-hoc 签名（保持 Identifier 不变）
codesign -f -s - --identifier com.clashguard.agent "$APP"
codesign -vv "$APP"

# 3. 让 launchd 重新读取：注销再注册
"$APP/Contents/MacOS/registrar" unregister
"$APP/Contents/MacOS/registrar" register

# 4. 核对
launchctl print "gui/$(id -u)/com.clashguard.agent" | grep 'run interval'
"$APP/Contents/MacOS/registrar" status    # 期望 enabled(1)
```

`RunAtLoad` 会让重新注册时立刻跑一轮，属正常；`WatchPaths` 事件触发和每日判断点不受影响。

## 配置

`clash-guard-required-config.json` 是运行时唯一参数源（**不要提交到 Git**）：

- `max_total_proxies`：实体节点硬顶，默认 50，允许 10–300。
- `health_url`、`group_interval`、`group_tolerance`：健康检查与自动组参数。
- `default_group`、`regions`、`extra_available`：地区专线配置；示例值全部是占位域名，请按自己的订阅替换。

`regions` 为空时不会派生地区专线节点，工具会退回到订阅原生节点 + 静态国家组模式。

## 安全与隐私

这个仓库**只含工具源码和空模板**，不含任何运行时数据。提交前请确认以下内容没有进入版本库：

- 订阅地址、订阅 token、订阅管理后台地址
- 节点 IP、UUID、密码、WS path、SNI / Host 等节点定义
- `country-groups.json`、`node-pool.json`、`node-country-map.json`、`pruned-nodes.json`
- `clash-verge.yaml`、`profiles.yaml`、任何 `.yaml` 运行配置
- 日志、备份、状态文件、`*.mmdb` / `*.dat` 地理库
- 本机绝对路径和用户名

`.gitignore` 已经按白名单思路排除了上述类别；`profile-enhancement.template.js` 里四个 `AUTO` 区块的数据被清空，只保留逻辑。源码里出现的 IP 仅为公共 DNS（`223.5.5.5` / `119.29.29.29`）和本地回环 `127.0.0.1`。

**推荐启用提交前自动拦截**，在仓库根目录执行一次即可（该设置存在本地 `.git/config`，不随 clone 分发，所以每位协作者都要各自执行一次）：

```bash
git config core.hooksPath .githooks
```

之后每次 `git commit` 都会自动审计**暂存区**；发现敏感内容或运行时数据就直接拒绝提交，不会等到推送才发现。手动全量自查：

```bash
python3 audit-secrets.py              # 扫描仓库全部文件
python3 audit-secrets.py --staged     # 只扫暂存区（hook 用的就是这条）
python3 audit-secrets.py --self-test  # 检查审计规则自身是否干净
```

规则只检测通用特征（订阅 URL / token、UUID、凭证赋值、本机绝对路径、非公共 IP、运行时数据文件名与扩展名），**不硬编码任何真实订阅域名、UID 或用户名**，因此换订阅、换机器后依然适用，脚本自身也不会携带秘密。退出码 0 = clean，1 = 阻断。

## 工作流程

```
订阅更新 / 定时兜底
  → worker 唤起（内核不在线则立即退出）
  → 事务：备份 → 隔离实例滚动探测 → 生成候选 → verge-mihomo -t 校验
  → 写回运行配置 → PUT /configs 热重载 → 出口采样
  → 成功则保留，失败则回滚备份
  → prune 每 2 小时最多检查一次，连续 3 轮才软删除持续 error 的节点
```

关键设计约束：断网时完全不动作；连续多轮 error 才删节点；删除前做组下限与当前选中节点保护；`store-selected` 负责在配置重建后回填用户手动选择。

### 调度频率

`templates/com.clashguard.agent.plist.example` 的 `StartInterval` 默认 **7200 秒（2 小时）**。这个值是按「节点稳定优先」定的，不是折中拍出来的：

- **出口可用性不靠守护频率**：`🚦 智能出口`（Fallback）、各地区 `url-test` 组、`🌐 全局兜底` 由 mihomo 内核自己按 `interval`（约 120–600 秒）测速并自动切换，坏节点会被立即绕开。守护跑多慢都不影响这一层。
- **真正影响稳定的是热重载次数**：`prune-dead-nodes.py` 一旦判定要删节点，就会重写运行配置并 `PUT /configs` 热重载。频繁唤起等于频繁重写，是最主要的抖动来源。常态无 error 时它零外网探测、零 YAML 解析，但一旦有 error 就是一次完整事务。
- 订阅更新由 `WatchPaths` 事件即时触发，与这个间隔无关；`./clash-guard-ctl.sh 维护` 也可显式立即触发。变慢的只有死节点清理和事务失败后的补跑。

其他约束：

- `StartCalendarInterval` 的每日 12:30 只是「是否该做周期性完整重测」的判断点（7 天一次），不是每天必然重测。
- `prune-dead-nodes.py` 的 `CONSECUTIVE = 3`（连续 3 轮 error 才删）按 2 小时一轮约 6 小时收敛。死节点留在配置里不影响出口（内核自动避开），所以慢是安全的。
- `MAX_ERROR_RATIO = 0.40`：error 占比超过 40% 时整轮跳过，判为上游整体抖动或本机网络波动，避免批量误删。这个值来自实测日志 —— 曾出现 57% error 仍删 17 个节点、把自建策略组一起砍掉的情况。
- 调整间隔的完整步骤见「修改调度间隔」，改动 bundle 内 plist 后必须重新签名并重新注册。

## 自检与排障

`./clash-guard-ctl.sh 自检`（或 `verify`）只读订阅与增强脚本，用 node vm 真实执行一次 `main()`，断言：

- 5 个注入变量（`MAX_TOTAL_PROXIES` / `COUNTRY_GROUPS` / `NODE_LABELS` / `DEFAULT_GROUP` / `SMART_GROUP`）全部已定义；
- `main()` 不抛异常、返回值可序列化、产出节点数大于 0；
- 产出的 `proxy-groups` 含「🚦 智能出口」。

为什么需要它：`node --check` 只验证语法，变量未定义这类 `ReferenceError` 语法完全合法，只有真跑才暴露 —— 2026-11-13 的「智能出口消失」就是这么溜过去的。改动注入逻辑、重建 profile、或发现策略组数量异常时都应跑一次；**退出码非 0 时不要继续维护事务**。可用 `--js <path>` 测一份待测副本，不碰生产配置。

工具内部还有三道自动门禁（详见 `CHANGELOG.md` v1.0.3）：写 JS 前的 5 变量断言、生命周期提交前的同类断言、候选配置必须含智能出口组的断言。最后一道专门防止「客户端已回退原生配置，守护却拿它当基准重建并热重载」把故障固化。

## 维护记录

每次升级、参数调整与事故复盘都记在 [CHANGELOG.md](CHANGELOG.md)，含 commit、验证结果与回滚位置。维护前请先读其中的「维护规范」。

## License

MIT
