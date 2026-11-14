# 升级维护记录（CHANGELOG）

当前版本：**v1.0.4** ｜ 仓库：`clash-guard`（PRIVATE，仓库全名见 `git remote -v`）｜ 记录按时间正序，最新在末尾。

## 维护规范

**任何对工具源码、模板、调度参数或部署方式的改动，都必须在此追加一条记录**，不能只改代码不留痕。每次维护按以下流程走完：

1. 改前备份（本机脚本 + `.app` bundle + 状态文件），记录备份目录。
2. 改动本机与仓库两份源码，保持内容一致（仓库侧必须过脱敏）。
3. 跑语法校验 + `./clash-guard-ctl.sh 自检` + `python3 audit-secrets.py`，把**实际命令与结果**写进「验证」栏。
4. 提交并推送，把短 commit hash 或版本 tag 写进记录，便于 `git revert`；发布版本同步打 `git tag vX.Y.Z`。
5. 在本文件追加版本条目，与代码同一批提交推送。

每条记录必填字段：

| 字段 | 要求 |
| --- | --- |
| 版本 / 日期 | `vX.Y.Z` + `[YYYY-MM-DD]` |
| Commit | 短 hash 或版本 tag |
| 变更分类 | `Added` / `Changed` / `Fixed` / `Security` / `Docs` |
| 影响范围 | 是否触碰运行配置、调度、签名 bundle；是否影响出口 |
| 验证 | 实际跑过的命令与观测结果，禁止写「应该没问题」 |
| 回滚 | 备份路径或可回退的 commit |

版本号规则：修 bug / 加防回归门禁 → 修订号 +1；改调度默认值或引入新行为 → 次版本 +1；架构或兼容性变化 → 主版本 +1。纯文档改动可并入下一版本，但仍要在条目里列出。

建议在以下时机主动跑 `./clash-guard-ctl.sh 自检`：改动注入逻辑后、订阅 profile 重建后、发现策略组数量异常时。

## 事故记录

### [2026-11-13] 「🚦 智能出口」策略组消失

- **现象**：Clash Verge 只剩订阅原生 8 个策略组，入口回落到「♻️ 自动选择」，自建的「🚦 智能出口」及地区优选组全部消失。
- **因果链**：增强脚本执行失败 → 客户端回退订阅原生配置 → `store-selected` 无法回填上次选择 → 守护以 8 组为基准重建并热重载，把回退状态固化。
- **根因**：`prune-dead-nodes.py` 重写 JS 的 `AUTO COUNTRY GROUPS` 区块时只注入 3 个变量，漏了 `var NODE_LABELS`；`main()` 直接读它，抛 `ReferenceError: NODE_LABELS is not defined`。`node --check` 查不出这类运行时错误。
- **修复**：补全 `NODE_LABELS` 与 `MAX_TOTAL_PROXIES`；两条注入路径统一为完整 5 变量模板；热重载恢复 13 组（v1.0.0）。
- **防回归**：v1.0.3 增加三道自动门禁 + 一个运行时自检工具，并用「故意删除 `NODE_LABELS`」的坏样本验证过拦截效果。

## 版本历史

### v1.0.0 — [2026-11-14] 初始开源

- Commit：`59cf0df`
- `Added`：10 个工具源码、`config.example.json`、JS 增强脚本空模板、LaunchAgent plist 模板、README / .gitignore / LICENSE / configure.sh，共 17 文件。
- `Fixed`：修复增强脚本 `AUTO COUNTRY GROUPS` 区块缺失 `NODE_LABELS` / `MAX_TOTAL_PROXIES`；修正 `prune-dead-nodes.py` 的精简注入模板为完整 5 变量。
- `Security`：全量脱敏，排除订阅地址与 token、订阅 UID、节点 IP / UUID / 凭证、运行时 JSON / YAML、日志备份、本机用户名路径；17 文件二次审计 0 命中。
- 影响范围：本机运行配置热重载恢复 13 组、三个入口指回智能出口；仓库为 PRIVATE，不对外可见。
- 验证：`verge-mihomo -t` 通过；`PUT /configs` 返回 204；内核查询 13 组且含智能出口。
- 回滚：备份 `~/.local/share/clash-guard-state/fix-20261114-110751/`；`git revert 59cf0df`。

### v1.0.1 — [2026-11-14] 调度 30 分钟 + 宿主 App 构建说明

- Commit：`d67e32f`
- `Changed`：LaunchAgent `StartInterval` 600 → 1800（30 分钟）；本机与仓库共 25 处兜底文案同步；`status.json` note 同步。
- `Added`：`build-registrar-app.sh`（编译 registrar、组装并签名宿主 App、生成启动器、幂等注册）；README 新增「关于 `Clash守护定时.app`」与「修改调度间隔」两节。
- `Docs`：澄清 `.app` 是 SMAppService 注册宿主、不能删；写明改 bundle 内 plist 必须重签名再注销/注册，否则 seal 失效。
- 影响范围：调度与签名 bundle；内核测速参数、订阅事件触发、运行配置均未改动。
- 验证：`run interval = 1800 seconds`、`STATUS: enabled(1)`、`codesign -vv` 通过、BTM uuid 未变、WatchPaths 保留；18 文件审计 0 命中。
- 回滚：备份 `~/.local/share/clash-guard-state/freq-20261114-112810/`；`git revert d67e32f`。

### v1.0.2 — [2026-11-14] 稳定性优先调优

- Commit：`e702248`
- `Changed`：`StartInterval` 1800 → **7200（2 小时）**；`prune-dead-nodes.py` 的 `MAX_ERROR_RATIO` 0.70 → **0.40**；`CONSECUTIVE = 3` 保持不变（约 6 小时收敛）；模板 plist 与两侧文案共 29 处同步。
- `Docs`：README「调度频率」重写，说明出口可用性由内核 URLTest / Fallback（120–600 秒）保障，热重载次数才是稳定性风险源。
- 决策依据：内核 30 个节点全部有延迟记录并自动绕开坏节点；`guard.log` 显示 11-13 一天触发 7 次热重载，其中 57% error 的一轮仍删 17 个节点、把配置从 13 组砍到 8 组。
- 影响范围：调度与死节点清理策略；**内核测速参数一律未动**，订阅事件与每日 12:30 判断点保留。变慢的只有死节点清理与失败补跑。
- 验证：11-13 的 12 轮日志回放，旧阈值放行 10 次、新阈值 7 次，拦下 57% / 44% / 54% 三轮批量 error；`run interval = 7200 seconds`、`enabled(1)`、13 组仍在；18 文件审计 0 命中。
- 回滚：备份 `~/.local/share/clash-guard-state/stability-20261114-113541/`；`git revert e702248`。

### v1.0.3 — [2026-11-14] 防回归门禁、运行时自检、维护记录

- Commit：`20f4d58`（代码与本记录同批；紧随其后的文档提交仅用于回填本行 hash）
- `Fixed`：补齐「回退状态被固化」的缺口 —— `prune-dead-nodes.py` 生成候选配置后、内核校验前，断言候选必须含 `smart_group`，否则拒绝提交并回滚。
- `Added`：`assert_country_block()` 写 JS 前的 5 变量 fail-closed 断言；`node-identity.validate_js_text()` 同步加入该断言；新增 `verify-enhancement-script.py`（node vm 真实执行 `main()`）；`clash-guard-ctl.sh` 新增 `自检 / verify` 命令；新增本 CHANGELOG。
- `Docs`：README 新增「自检与排障」一节；文件清单补充自检脚本。
- 背景：原有 `node --check` 只能查语法，`NODE_LABELS` 缺失是运行时错误，侥幸通过了校验；prune 这条独立路径也没有事务链路里已有的「智能出口组存在」断言。
- 影响范围：**只改校验逻辑与工具，不触碰运行配置、调度、签名 bundle，不影响出口**。
- 验证：`./clash-guard-ctl.sh 自检` 通过（30 节点 / 13 组 / 12382 规则 / 5 个变量齐全）；故意删除 `NODE_LABELS` 构造坏样本后，两道文本断言均报「缺少变量声明: NODE_LABELS」，运行时自检退出码 1 并报 `ReferenceError: NODE_LABELS is not defined`，健康脚本全部放行。
- 回滚：备份 `~/.local/share/clash-guard-state/gate-20261114-115827/`；`git revert 20f4d58`。

### v1.0.4 — [2026-11-14] 脱敏审计固化、版本 tag

- Commit / Tag：`v1.0.4`（发布提交）；同时补打历史 tag `v1.0.0` → `59cf0df`、`v1.0.1` → `d67e32f`、`v1.0.2` → `e702248`、`v1.0.3` → `20f4d58`。
- `Security`：新增 `audit-secrets.py`，把此前每次提交前临时手写的 inline 审计变成仓库内可复用工具；新增 `.githooks/pre-commit`，提交时自动审计暂存区、命中即阻断。规则只检测通用特征（订阅 URL/token、UUID、凭证赋值、本机绝对路径、非公共 IPv4、运行时数据文件名与扩展名），不硬编码任何真实订阅域名、UID 或用户名，脚本自身零命中。
- `Changed`：维护规范第 3 步改为调用 `audit-secrets.py`，第 4 步要求发布时同步打 tag；Commit 字段允许写版本 tag；v1.0.3 的回滚占位补成明确 hash。
- `Docs`：README 文件清单补两个新文件；「安全与隐私」把原先两条手工 `grep` 换成自动拦截的启用命令、三种自查模式与退出码语义。
- 背景：v1.0.0–v1.0.3 的「零敏感命中」全靠每次临时写的审计命令，仓库里没有任何可复用保障；协作者 clone 后手动加一份运行配置就可能泄密。另外版本只存在于 CHANGELOG 文本中，无法 `git checkout v1.0.3`。
- 影响范围：**纯仓库侧工具与文档，本机零改动**；不触碰运行配置、调度、签名 bundle、内核与出口。
- 验证：`audit-secrets.py --self-test` 2 文件 0 命中；全仓 22 文件 0 命中；故障注入造出「订阅地址 token / 运行配置 yaml / 本机路径 + 私有 IP」三份样本，退出码 1 且逐条报出行号；`git config core.hooksPath .githooks` 后往暂存区塞一份带订阅地址的文件，`sh .githooks/pre-commit` 退出码 1、HEAD 保持 `4afd5eb` 未产生提交；两个新文件均未被 `.gitignore` 忽略。
- 回滚：`git revert <v1.0.4 发布提交>`；本机无需回滚（无本机改动）。
