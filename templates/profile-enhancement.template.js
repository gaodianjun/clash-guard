// Clash Verge Rev — profile enhancement script
// 生成/维护：本地维护脚本 2026-11-09
//
// 目标
//   1) 国内流量硬直连：订阅里 928 条规则指向「🎯 全球直连」selector，
//      而该 selector 被切到「🚀 节点选择」，导致国内流量实际走代理。
//      这里把目标统一改成内建 DIRECT，不再受 UI 选择影响。
//   2) 补齐订阅未收录的国内域名 + GEOSITE 兜底。
//   3) 地区专线（2026-11-09 晚新增，推荐）：
//      上游订阅 的 Worker 会解析节点 WS path 里的 /proxyip=<域名>，
//      用该地区的反代 IP 池出网。实测 path=/ 时在 SG/US 之间漂移，
//      path=/proxyip=ProxyIP.US.. 时 5/5 稳定 US/SJC。
//      因此从订阅现有节点动态派生「地区专线」节点，地区由服务端锁定，
//      不依赖节点名 —— 订阅更新后节点改名也能自动重建。
//   4) 旧的「按实测出口国家静态分组」保留为回退选项，但不再作为默认。
//      订阅节点名会变（订阅节点N -> CF官方优选N，交集 0），
//      静态名单在下一次订阅更新后会整体失效，故默认改用地区专线。
//   5) 订阅自带的自动组（自动选择/故障转移/负载均衡）成员按当前全部
//      可用实体重建，允许超过单批订阅节点数，但实体总数受
//      MAX_TOTAL_PROXIES 硬顶封顶（默认 50，由必需参数源配置并注入）。
//      只修正明文 HTTP 健康检查；select 组（含用户手动选择）与自建组不动。
//   6) 节点统一展示名「地区 + 物理入口」，替换订阅原名与 #n 别名；
//      名字由 server:port 与实测出口决定，所有组引用同步更新。
//
// 幂等：重复执行不会重复插入规则、节点或策略组。
// 【生产必需 · 勿删】策略组参数文件为 clash-guard-required-config.json（工作区内）。
// 下方 AUTO 段由国家组维护脚本按实测结果注入，不依赖地区列表实验脚本。

/* BEGIN AUTO COUNTRY GROUPS */
var MAX_TOTAL_PROXIES = 50;
var USE_VERIFIED_POOL = false;
var COUNTRY_GROUPS = [];
var NODE_LABELS = {};
var DEFAULT_GROUP = "🇺🇸 美国优选";
var SMART_GROUP = "🚦 智能出口";
/* END AUTO COUNTRY GROUPS */

/* BEGIN AUTO POOL PROXIES */
var POOL_PROXIES = [];
/* END AUTO POOL PROXIES */

/* BEGIN AUTO PRUNED PROXIES */
var PRUNED_PROXIES = [];
/* END AUTO PRUNED PROXIES */

/* BEGIN AUTO REGION LINES */
var REGION_TEMPLATE_COUNT = 4;
var REGION_HEALTH_URL = "https://www.google.com/generate_204";
var REGION_DEFAULT_GROUP = "🇺🇸 美国优选";
var REGION_LINES = [];
/* END AUTO REGION LINES */

var HEALTH_URL = "https://www.gstatic.com/generate_204";
var SELECTORS = ["🚀 节点选择", "🐟 漏网之鱼", "☁️ CloudFlareCDN"];
// 动态兜底组：成员直接取订阅现有点，不依赖任何节点名快照。
// 订阅节点名会变（订阅节点N -> CF官方优选N），旧的静态国家组会整体失效；
// 该组随订阅更新自动重建，放在 selector 候选首位，保证任何时候都有可用出口。
var FALLBACK_GROUP = "🌐 全局兜底";
// 所有自建组统一 url-test：按延迟自动选最低，选具体节点才钉死。
var GROUP_TYPE = "url-test";
var GROUP_INTERVAL = 120;
var GROUP_TOLERANCE = 50;

// 订阅已覆盖 56/81 个常见国内域名，这里只补未收录的 25 个
var CN_EXTRA = [
  "doubao.com", "deepseek.com", "moonshot.cn", "zhipuai.cn", "minimaxi.com",
  "siliconflow.cn", "volcengine.com", "12306.cn", "gitee.com", "juejin.cn",
  "acfun.cn", "yeah.net", "quark.cn", "uc.cn", "wx.qq.com", "weixin.qq.com",
  "360.cn", "10086.cn", "189.cn", "icbc.com.cn", "ccb.com", "boc.cn",
  "unionpay.com", "tieba.com", "didi.com"
];

function contains(list, item) {
  for (var i = 0; i < list.length; i++) {
    if (list[i] === item) return true;
  }
  return false;
}

// 自建组识别：「优选」= 旧的静态国家组，「专线」= 新的服务端地区组。
// 订阅具体节点本身叫「订阅节点N / CF官方优选N」，同样含「优选」，
// 必须用 proxyNames 排除，否则会被从 selector 候选里误删，无法手动钉死。
function isManaged(name, proxyNames) {
  return typeof name === "string" &&
         (name.indexOf("优选") !== -1 || name.indexOf("专线") !== -1 ||
          name.indexOf("兜底") !== -1 || name.indexOf("智能") !== -1) &&
         !contains(proxyNames, name);
}

// 派生节点名格式 XX-01（两位大写地区码 + 两位序号），用于幂等清理
function isDerived(name) {
  if (typeof name !== "string" || name.length !== 5 || name.charAt(2) !== "-") return false;
  var a = name.charAt(0), b = name.charAt(1), c = name.charAt(3), d = name.charAt(4);
  return a >= "A" && a <= "Z" && b >= "A" && b <= "Z" &&
         c >= "0" && c <= "9" && d >= "0" && d <= "9";
}

// 不依赖 JSON 对象的浅/深拷贝，兼容 Clash Verge 的 JS 引擎
function cloneProxy(p) {
  var out = {}, k, h;
  for (k in p) if (Object.prototype.hasOwnProperty.call(p, k)) out[k] = p[k];
  var o = p["ws-opts"];
  if (o) {
    var n = {};
    for (k in o) if (Object.prototype.hasOwnProperty.call(o, k)) n[k] = o[k];
    if (o.headers) {
      h = {};
      for (k in o.headers) if (Object.prototype.hasOwnProperty.call(o.headers, k)) h[k] = o.headers[k];
      n.headers = h;
    }
    out["ws-opts"] = n;
  }
  return out;
}

function pad2(n) { return n < 10 ? "0" + n : "" + n; }

// 客户端重启/重建 profile 时只加载订阅原始节点，事务里合并进来的「实测可用实体」
// （旧订阅版本的实体、同名不同实体的别名）会全部丢失，导致国家组缩水甚至整组消失。
// 这里把维护时写入的实测实体按名字覆盖回去：同名覆盖、缺失追加。
// 覆盖是刻意的：订阅里同名节点可能已漂移成别的国家，池里的才是本轮实测过的实体。
// 只处理国家组真正引用的实体，其余订阅节点原样保留，用户手动选具体节点不受影响。
function identityValue(value) {
  var out, keys, i;
  if (value === null || typeof value === "undefined") return value;
  if (Object.prototype.toString.call(value) === "[object Array]") {
    out = [];
    for (i = 0; i < value.length; i++) out.push(identityValue(value[i]));
    return out;
  }
  if (typeof value === "object") {
    out = {}; keys = [];
    for (var k in value) if (Object.prototype.hasOwnProperty.call(value, k) && k !== "name") keys.push(k);
    keys.sort();
    for (i = 0; i < keys.length; i++) out[keys[i]] = identityValue(value[keys[i]]);
    return out;
  }
  if (typeof value === "string") return value.replace(/^\s+|\s+$/g, "");
  return value;
}

function identityKey(proxy) {
  if (!proxy || typeof proxy !== "object") return "";
  var keys = ["type","server","port","uuid","password","username","cipher","flow","auth",
    "network","servername","sni","client-fingerprint","alpn","tls","skip-cert-verify",
    "ws-opts","grpc-opts","h2-opts","http-opts","reality-opts","plugin","plugin-opts",
    "obfs","obfs-password","headers","host","path","udp","tfo","ip-version","protocol-param",
    "private-key","public-key","pre-shared-key","reserved","mtu","ip"];
  var body = {}, i, key;
  for (i = 0; i < keys.length; i++) {
    key = keys[i];
    if (Object.prototype.hasOwnProperty.call(proxy, key)) body[key] = identityValue(proxy[key]);
  }
  if (body.server) body.server = String(body.server).toLowerCase();
  if (Object.prototype.hasOwnProperty.call(body, "port")) body.port = Number(body.port);
  return JSON.stringify(body);
}

// 软删除按完整链路实体判定，不按名字；同名但地址/UUID/SNI/WS path 不同的新节点不受影响。
// 若某个历史实体在维护事务中重新三轮验证通过，它会进入 POOL_PROXIES，显式恢复优先于黑名单。
function filterPrunedProxies(config) {
  if (!PRUNED_PROXIES || PRUNED_PROXIES.length === 0) return;
  var restored = {}, blocked = {}, i, p, key, src = config.proxies || [], kept = [];
  for (i = 0; i < POOL_PROXIES.length; i++) restored[identityKey(POOL_PROXIES[i])] = true;
  for (i = 0; i < PRUNED_PROXIES.length; i++) blocked[identityKey(PRUNED_PROXIES[i])] = true;
  for (i = 0; i < src.length; i++) {
    p = src[i]; key = identityKey(p);
    if (blocked[key] && !restored[key]) continue;
    kept.push(p);
  }
  config.proxies = kept;
}

function applyPoolProxies(config) {
  if (!POOL_PROXIES || POOL_PROXIES.length === 0) return;
  var src = config.proxies || [];
  var pool = {}, verified = {}, ordered = [], kept = [], i, nm;
  for (i = 0; i < POOL_PROXIES.length; i++) {
    if (POOL_PROXIES[i] && POOL_PROXIES[i].name) {
      pool[POOL_PROXIES[i].name] = true;
      verified[identityKey(POOL_PROXIES[i])] = true;
      ordered.push(cloneProxy(POOL_PROXIES[i]));
    }
  }
  for (i = 0; i < src.length; i++) {
    nm = typeof src[i] === "string" ? src[i] : src[i].name;
    if (Object.prototype.hasOwnProperty.call(pool, nm) || verified[identityKey(src[i])]) continue;
    // 已提交的国家组使用最后一轮核验快照，等守护提交后再切换订阅。
    if (typeof USE_VERIFIED_POOL === "undefined" || !USE_VERIFIED_POOL) kept.push(src[i]);
  }
  for (i = 0; i < ordered.length; i++) kept.push(ordered[i]);
  config.proxies = kept;
}

// 统一展示名：地区（实测出口）+ 物理入口（server:port）。
// 订阅原名只是槽位，历史实体的 #n 别名对使用者没有辨识度；名字只由实体
// 本身决定，同一实体跨订阅批次保持一致。所有组引用与静态国家组名单一起更新。
function applyNodeLabels(config) {
  var rename = {}, used = {}, src = config.proxies || [];
  var groups = config["proxy-groups"] || [];
  var i, j, p, g, key, label, old, nodes;
  for (i = 0; i < src.length; i++) {
    p = src[i];
    if (!p || typeof p !== "object") continue;
    key = String(p.server || "?").toLowerCase() + ":" + p.port;
    label = NODE_LABELS[key] || p.name;
    if (used[label]) { used[label] += 1; label = label + " #" + used[label]; }
    else { used[label] = 1; }
    old = p.name;
    if (old !== label) rename[old] = label;
    p.name = label;
  }
  for (i = 0; i < groups.length; i++) {
    g = groups[i];
    if (!g || !g.proxies) continue;
    for (j = 0; j < g.proxies.length; j++) {
      if (rename[g.proxies[j]]) g.proxies[j] = rename[g.proxies[j]];
    }
  }
  for (i = 0; i < COUNTRY_GROUPS.length; i++) {
    nodes = COUNTRY_GROUPS[i].nodes || [];
    for (j = 0; j < nodes.length; j++) {
      if (rename[nodes[j]]) nodes[j] = rename[nodes[j]];
    }
  }
}

function main(config, profileName) {
  filterPrunedProxies(config);
  var subscriptionIdentities = {};
  var inputProxies = config.proxies || [];
  for (var k = 0; k < inputProxies.length; k++) {
    var inputProxy = inputProxies[k];
    subscriptionIdentities[identityKey(inputProxy) || inputProxy] = true;
  }
  applyPoolProxies(config);
  applyNodeLabels(config);
  // 历史池可能为同一个订阅实体补上已验证的名字，仍按订阅实体优先保留。
  var subscriptionNames = {};
  var availableProxies = config.proxies || [];
  for (k = 0; k < availableProxies.length; k++) {
    var candidate = availableProxies[k];
    if (subscriptionIdentities[identityKey(candidate) || candidate]) {
      subscriptionNames[typeof candidate === "string" ? candidate : candidate.name] = true;
    }
  }
  var rules = config.rules || [];
  var groups = config["proxy-groups"] || [];
  var i, j, r, g, filtered, idx, spec, available, orderedNames;

  // ---- 1. 直连硬生效 ----
  for (i = 0; i < rules.length; i++) {
    r = rules[i];
    if (typeof r === "string" && r.indexOf(",🎯 全球直连") !== -1) {
      rules[i] = r.replace(",🎯 全球直连", ",DIRECT");
    }
  }

  // ---- 2. 补充国内直连规则 ----
  // 插入点 = 最后一条指向「🚀 节点选择」的规则之后。
  // 这样 9207 条广告拦截规则与所有海外代理规则仍然优先，不会被误伤。
  if (!contains(rules, "GEOSITE,cn,DIRECT")) {
    var insertAt = -1;
    for (i = 0; i < rules.length; i++) {
      if (typeof rules[i] === "string" && rules[i].indexOf(",🚀 节点选择") !== -1) {
        insertAt = i;
      }
    }
    if (insertAt < 0) insertAt = rules.length > 2 ? rules.length - 2 : 0;

    var block = [];
    block.push("DOMAIN-SUFFIX,services.googleapis.cn,🚀 节点选择");
    block.push("GEOSITE,private,DIRECT");
    block.push("GEOSITE,cn,DIRECT");
    for (j = 0; j < CN_EXTRA.length; j++) {
      block.push("DOMAIN-SUFFIX," + CN_EXTRA[j] + ",DIRECT");
    }
    for (j = block.length - 1; j >= 0; j--) {
      rules.splice(insertAt + 1, 0, block[j]);
    }
  }

  // ---- 3. 订阅原始节点（剔除上一次运行派生出的专线节点，保证幂等）----
  var rawProxies = config.proxies || [];
  var baseProxies = [];
  for (i = 0; i < rawProxies.length; i++) {
    var nm = typeof rawProxies[i] === "string" ? rawProxies[i] : rawProxies[i].name;
    if (!isDerived(nm)) baseProxies.push(rawProxies[i]);
  }
  var proxyNames = [];
  for (i = 0; i < baseProxies.length; i++) {
    proxyNames.push(typeof baseProxies[i] === "string" ? baseProxies[i] : baseProxies[i].name);
  }

  // ---- 4. 从订阅节点均匀取模板，派生「地区专线」节点 ----
  // 只改 ws-opts.path 追加 /proxyip=<地区域名>，其他字段（server/SNI/Host/UUID）原样保留。
  var templates = [], stride = 1;
  if (baseProxies.length > REGION_TEMPLATE_COUNT) {
    stride = Math.floor(baseProxies.length / REGION_TEMPLATE_COUNT);
    if (stride < 1) stride = 1;
  }
  for (i = 0; i < baseProxies.length && templates.length < REGION_TEMPLATE_COUNT; i += stride) {
    if (typeof baseProxies[i] !== "string" && baseProxies[i]["ws-opts"]) {
      templates.push(baseProxies[i]);
    }
  }

  var derived = [];
  var regionBuilt = [];
  for (i = 0; i < REGION_LINES.length; i++) {
    spec = REGION_LINES[i];
    var members = [];
    for (j = 0; j < templates.length; j++) {
      var p = cloneProxy(templates[j]);
      p.name = spec.tag + "-" + pad2(j + 1);
      var opts = p["ws-opts"] || {};
      var rawPath = opts.path || "/";
      var head = rawPath, tail = "";
      var q = rawPath.indexOf("?");
      if (q >= 0) { head = rawPath.substring(0, q); tail = rawPath.substring(q); }
      var prefix = (head === "" || head === "/") ? "" : head;
      if (prefix.length > 0 && prefix.charAt(prefix.length - 1) === "/") {
        prefix = prefix.substring(0, prefix.length - 1);
      }
      opts.path = prefix + "/proxyip=" + spec.domain + tail;
      p["ws-opts"] = opts;
      derived.push(p);
      members.push(p.name);
    }
    if (members.length === 0) continue;

    idx = -1;
    for (j = 0; j < groups.length; j++) {
      if (groups[j].name === spec.name) idx = j;
    }
    if (idx >= 0) {
      groups[idx].type = GROUP_TYPE;
      groups[idx].url = REGION_HEALTH_URL;
      groups[idx].interval = GROUP_INTERVAL;
      groups[idx].tolerance = GROUP_TOLERANCE;
      groups[idx].proxies = members;
    } else {
      groups.push({
        name: spec.name, type: GROUP_TYPE, url: REGION_HEALTH_URL,
        interval: GROUP_INTERVAL, tolerance: GROUP_TOLERANCE, proxies: members
      });
    }
    regionBuilt.push(spec.name);
  }
  // ---- 4a. 节点总数硬顶：订阅实体在前、POOL_PROXIES 历史池追加在后，
  // 按此顺序优先保留；先给地区派生节点留位，客户端列表不会随订阅批次无限增长。
  // MAX_TOTAL_PROXIES 由 refresh-country-groups.py 从必需参数源注入 AUTO 区块。
  var maxTotal = (typeof MAX_TOTAL_PROXIES === "number" &&
                  MAX_TOTAL_PROXIES >= 10 && MAX_TOTAL_PROXIES <= 300)
                 ? Math.floor(MAX_TOTAL_PROXIES) : 50;
  var allowBase = Math.max(1, maxTotal - derived.length);
  if (baseProxies.length > allowBase) {
    // 稳定分区：本版订阅实体在前，历史池补回的在后，各自保持原顺序。
    // 订阅本身超过硬顶时只保留前 allowBase 个订阅，历史池一个都不进。
    var fromSubscription = [], fromPool = [];
    for (i = 0; i < baseProxies.length; i++) {
      var bn = typeof baseProxies[i] === "string" ? baseProxies[i] : baseProxies[i].name;
      (subscriptionNames[bn] ? fromSubscription : fromPool).push(baseProxies[i]);
    }
    baseProxies = fromSubscription.concat(fromPool).slice(0, allowBase);
    proxyNames = [];
    for (i = 0; i < baseProxies.length; i++) {
      proxyNames.push(typeof baseProxies[i] === "string" ? baseProxies[i] : baseProxies[i].name);
    }
  }
  config.proxies = baseProxies.concat(derived);

  // ---- 4b. 动态兜底组（成员 = 订阅全部原始节点，永不失效）----
  var fallbackMembers = [], fallbackBuilt = false;
  for (i = 0; i < baseProxies.length; i++) {
    fallbackMembers.push(typeof baseProxies[i] === "string" ? baseProxies[i] : baseProxies[i].name);
  }
  if (fallbackMembers.length > 0) {
    fallbackBuilt = true;
    idx = -1;
    for (j = 0; j < groups.length; j++) {
      if (groups[j].name === FALLBACK_GROUP) idx = j;
    }
    if (idx >= 0) {
      groups[idx].type = GROUP_TYPE;
      groups[idx].url = HEALTH_URL;
      groups[idx].interval = 600;
      groups[idx].lazy = true;
      groups[idx].tolerance = 100;
      groups[idx].proxies = fallbackMembers;
    } else {
      groups.push({
        name: FALLBACK_GROUP, type: GROUP_TYPE, url: HEALTH_URL,
        interval: 600, lazy: true, tolerance: 100, proxies: fallbackMembers
      });
    }
  }

  // ---- 5. 订阅自带的自动组：成员按当前全部可用实体重建 ----
  // 订阅原组只引用单批订阅的节点名，订阅换 IP 后大半引用失效（内核会自动
  // 丢弃），会漏掉历史池补回的已验证实体。只要实体可用就入组，数量允许
  // 超过单批订阅数；实体总数由 MAX_TOTAL_PROXIES 封顶（默认 50，可配置），
  // 与 node-identity.py / Ruby 维护脚本同口径。
  // 只动 url-test / fallback / load-balance 三类自动组；select 组（含用户
  // 手动选择）与自建组一律不动。明文 HTTP 健康检查仍只做 URL 修正。
  for (i = 0; i < groups.length; i++) {
    g = groups[i];
    if (!g || isManaged(g.name, proxyNames)) continue;
    if (g.url === "http://www.gstatic.com/generate_204") g.url = HEALTH_URL;
    if (g.type !== "url-test" && g.type !== "fallback" && g.type !== "load-balance") continue;
    g.proxies = fallbackMembers.slice(0);
  }

  // ---- 6. 实测出口国家组，交由 mihomo 按延迟选择节点----
  var legacyBuilt = [];
  for (i = 0; i < COUNTRY_GROUPS.length; i++) {
    spec = COUNTRY_GROUPS[i];
    available = [];
    for (j = 0; j < spec.nodes.length; j++) {
      if (contains(proxyNames, spec.nodes[j])) available.push(spec.nodes[j]);
    }
    if (available.length === 0) continue;

    idx = -1;
    for (j = 0; j < groups.length; j++) {
      if (groups[j].name === spec.name) idx = j;
    }
    if (idx >= 0) {
      groups[idx].type = GROUP_TYPE;
      groups[idx].url = HEALTH_URL;
      groups[idx].interval = GROUP_INTERVAL;
      groups[idx].lazy = true;
      groups[idx].tolerance = 0;
      groups[idx].proxies = available;
    } else {
      groups.push({
        name: spec.name, type: GROUP_TYPE, url: HEALTH_URL,
        interval: GROUP_INTERVAL, lazy: true, tolerance: 0, proxies: available
      });
    }
    legacyBuilt.push(spec.name);
  }

  // ---- 6b. 智能出口：美国组 -> 美国实体二次兜底 -> 其他国家 ----
  // 美国组按延迟选最快；若嵌套组这一层短暂误报 Error，fallback 继续逐个
  // 尝试同一批已验证美国实体，只有它们也全部不可用才落到其他国家。
  // 用户手动切换入口（如 ♻️ 自动选择）不受本组影响。
  var smartBuilt = false;
  var usReady = contains(legacyBuilt, DEFAULT_GROUP);
  var usNodes = [];
  for (i = 0; i < COUNTRY_GROUPS.length; i++) {
    if (COUNTRY_GROUPS[i].name === DEFAULT_GROUP) {
      for (j = 0; j < COUNTRY_GROUPS[i].nodes.length; j++) {
        if (contains(proxyNames, COUNTRY_GROUPS[i].nodes[j])) {
          usNodes.push(COUNTRY_GROUPS[i].nodes[j]);
        }
      }
    }
  }
  var smartProxies = [];
  var usPreferred = usNodes.length > 0 && usReady;
  if (usPreferred) {
    smartProxies.push(DEFAULT_GROUP);
    // 第二层仍是美国具体节点，防止美国组自身的嵌套健康检查短暂误报。
    for (i = 0; i < usNodes.length; i++) smartProxies.push(usNodes[i]);
    // 最后才加入非美国节点，作为美国全部不可用时的不断网兜底。
    for (i = 0; i < fallbackMembers.length; i++) {
      if (!contains(usNodes, fallbackMembers[i])) smartProxies.push(fallbackMembers[i]);
    }
  } else {
    for (i = 0; i < fallbackMembers.length; i++) smartProxies.push(fallbackMembers[i]);
  }
  if (fallbackMembers.length > 0) {
    smartBuilt = true;
    var smartSpec;
    if (usPreferred) {
      smartSpec = {
        name: SMART_GROUP, type: "fallback", url: HEALTH_URL,
        interval: 317, lazy: true, proxies: smartProxies
      };
    } else {
      smartSpec = {
        name: SMART_GROUP, type: GROUP_TYPE, url: HEALTH_URL,
        interval: GROUP_INTERVAL, tolerance: GROUP_TOLERANCE,
        proxies: smartProxies.slice(0)
      };
    }
    idx = -1;
    for (j = 0; j < groups.length; j++) {
      if (groups[j].name === SMART_GROUP) idx = j;
    }
    if (idx >= 0) groups[idx] = smartSpec;
    else groups.push(smartSpec);
  }

  // ---- 7. 自建组排序：智能出口 -> 全局兜底 -> 旧静态组 -> 订阅原组 ----
  orderedNames = [];
  if (smartBuilt) orderedNames.push(SMART_GROUP);
  if (fallbackBuilt) orderedNames.push(FALLBACK_GROUP);
  if (contains(regionBuilt, REGION_DEFAULT_GROUP)) orderedNames.push(REGION_DEFAULT_GROUP);
  for (i = 0; i < regionBuilt.length; i++) {
    if (!contains(orderedNames, regionBuilt[i])) orderedNames.push(regionBuilt[i]);
  }
  for (i = 0; i < legacyBuilt.length; i++) {
    if (!contains(orderedNames, legacyBuilt[i])) orderedNames.push(legacyBuilt[i]);
  }

  var byName = {};
  for (i = 0; i < groups.length; i++) byName[groups[i].name] = groups[i];
  var ordered = [];
  for (i = 0; i < orderedNames.length; i++) {
    if (byName[orderedNames[i]]) ordered.push(byName[orderedNames[i]]);
  }
  for (i = 0; i < groups.length; i++) {
    if (!isManaged(groups[i].name, proxyNames)) ordered.push(groups[i]);
  }
  groups = ordered;

  // 自建组作为 selector 候选置顶；具体节点（含派生节点）保留，可手动钉死
  for (i = 0; i < groups.length; i++) {
    g = groups[i];
    if (g.type === "select" && contains(SELECTORS, g.name) && g.proxies) {
      var rest = [];
      for (j = 0; j < g.proxies.length; j++) {
        if (!isManaged(g.proxies[j], proxyNames)) rest.push(g.proxies[j]);
      }
      g.proxies = orderedNames.concat(rest);
    }
  }

  // ---- 8. 国内域名走国内 DNS，避免被解析到海外 CDN IP ----
  if (!config.dns) config.dns = {};
  if (!config.dns["nameserver-policy"]) config.dns["nameserver-policy"] = {};
  config.dns["nameserver-policy"]["geosite:cn"] = ["223.5.5.5", "119.29.29.29"];
  config.dns["direct-nameserver"] = ["223.5.5.5", "119.29.29.29"];

  config.rules = rules;
  config["proxy-groups"] = groups;
  return config;
}
