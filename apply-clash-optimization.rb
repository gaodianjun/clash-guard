#!/usr/bin/env ruby
# 把 spuLGeytsVh4.js 的等价变换一次性应用到 Clash Verge 已生成的运行配置。
# JS 扩展负责订阅更新后自动复现；本脚本负责让改动立即生效。
# 【生产必需 · 勿删】策略组参数来自同目录 clash-guard-required-config.json。
# 该文件不是实验残留：health_url / group_interval / default_group / template_count
# 等运行时参数都由它提供，缺失会导致整个订阅维护事务中止。
# 旧静态国家组来自 country-groups.json，仅作回退选项。
# 用法: ruby apply-clash-optimization.rb <输入yaml> <输出yaml>
require 'yaml'
require 'json'

REGIONS_PATH = File.join(__dir__, 'clash-guard-required-config.json')
abort "缺少必需配置 #{REGIONS_PATH}" unless File.exist?(REGIONS_PATH)
REGIONS = JSON.parse(File.read(REGIONS_PATH, encoding: 'utf-8'))
REGION_LINES = REGIONS['regions'] || []
REGION_HEALTH = REGIONS['health_url']
TEMPLATE_COUNT = (REGIONS['template_count'] || 12).to_i
DEFAULT_REGION = REGIONS['default_group'].to_s
# 节点总数硬顶（可配置，默认 50）：客户端列表不随订阅批次无限增长。
# 与 node-identity.py 的 candidate_cap() 同口径，兼容旧键。
_raw_cap = (REGIONS['max_total_proxies'] || REGIONS['max_candidate_proxies'] ||
            REGIONS['candidate_soft_cap'] || 50).to_i
MAX_TOTAL_PROXIES = [[_raw_cap, 10].max, 300].min

COUNTRY_PATH = File.join(__dir__, 'country-groups.json')
COUNTRY_DATA = File.exist?(COUNTRY_PATH) ?
  JSON.parse(File.read(COUNTRY_PATH, encoding: 'utf-8')) : {}
COUNTRY_GROUPS = COUNTRY_DATA['groups'] || []
# 统一展示名标签：key = server:port，value = 「地区 + 物理入口」。
# 订阅原名只是槽位，历史实体的 #n 别名也没有辨识度，都不再出现在 UI。
NODE_LABELS = COUNTRY_DATA['labels'] || {}
# 保留所有历史上由本工具创建的国家组名称。当前轮某国家无合格节点时，
# 仍要识别并移除上一轮残留组，不能靠名称关键词猜测用户组。
MANAGED_COUNTRY_NAMES = ((COUNTRY_DATA['managed_group_names'] || []) +
                         COUNTRY_GROUPS.map { |g| g['name'] }).compact.uniq

US_GROUP_NAME = (COUNTRY_GROUPS.find { |g| g['loc'] == 'US' } || {})['name'] || '🇺🇸 美国优选'
HEALTH = 'https://www.gstatic.com/generate_204'
SELECTORS = ['🚀 节点选择', '🐟 漏网之鱼', '☁️ CloudFlareCDN']
# 动态兜底组：成员取订阅现有点，不依赖任何节点名快照，订阅更新后自动重建
FALLBACK_GROUP = '🌐 全局兜底'
SMART_GROUP = '🚦 智能出口'
GROUP_TYPE = 'url-test'
GROUP_INTERVAL = (REGIONS['group_interval'] || 120).to_i
GROUP_TOLERANCE = (REGIONS['group_tolerance'] || 50).to_i
CN_EXTRA = %w[
  doubao.com deepseek.com moonshot.cn zhipuai.cn minimaxi.com siliconflow.cn
  volcengine.com 12306.cn gitee.com juejin.cn acfun.cn yeah.net quark.cn uc.cn
  wx.qq.com weixin.qq.com 360.cn 10086.cn 189.cn icbc.com.cn ccb.com boc.cn
  unionpay.com tieba.com didi.com
]

src, dst = ARGV[0], ARGV[1]
abort "用法: ruby #{$0} <输入yaml> <输出yaml>" unless src && dst
cfg = YAML.load_file(src)

# 1) 直连硬生效
rules = cfg['rules'] || []
rules.map! do |r|
  r.is_a?(String) && r.include?(",🎯 全球直连") ? r.gsub(",🎯 全球直连", ',DIRECT') : r
end

# 2) 逐条补充国内直连规则。不能用单条 GEOSITE,cn 代表整块都存在，
# 否则配置只含其中一条时，其余规则永远无法自愈。
insert_at = -1
rules.each_with_index do |r, i|
  insert_at = i if r.is_a?(String) && r.include?(",🚀 节点选择")
end
insert_at = [rules.size - 2, 0].max if insert_at < 0
cn_block = [
  'DOMAIN-SUFFIX,services.googleapis.cn,🚀 节点选择',
  'GEOSITE,private,DIRECT',
  'GEOSITE,cn,DIRECT'
] + CN_EXTRA.map { |d| "DOMAIN-SUFFIX,#{d},DIRECT" }
missing_cn = cn_block.reject { |rule| rules.include?(rule) }
rules.insert(insert_at + 1, *missing_cn) unless missing_cn.empty?

# 3) 订阅原始节点。只删除能由本工具地区配置精确证明的派生节点：
# 名字匹配地区 tag-NN 且 ws path 含对应 /proxyip=<domain>。合法订阅节点 US-01
# 等不能只因名字格式相同就被删除。
raw = cfg['proxies'] || []
derived_proxy = lambda do |p|
  next false unless p.is_a?(Hash) && p['ws-opts'].is_a?(Hash)
  name = p['name'].to_s
  path = p.dig('ws-opts', 'path').to_s
  REGION_LINES.any? do |spec|
    name.match?(/\A#{Regexp.escape(spec['tag'].to_s)}-\d{2}\z/) &&
      path.include?("/proxyip=#{spec['domain']}")
  end
end
base = raw.reject { |p| derived_proxy.call(p) }

# 3-pre) 硬顶裁剪：node-identity.py 的合并计划已按「手动选中 > 本版订阅 >
# 历史池」排好序并截断到硬顶，客户端重建路径则由 Script profile 显式分区，
# 所以这里按输入顺序取前 N 个即为订阅优先，绝不会让历史池挤掉新订阅。
# 先预留地区派生节点的位子（派生数 <= 地区数 × 模板数，最多占一半），
# 使最终 cfg['proxies'] = base + derived 不超过 MAX_TOTAL_PROXIES。
derived_reserve = [REGION_LINES.size * TEMPLATE_COUNT, MAX_TOTAL_PROXIES / 2].min
allowed_base = [MAX_TOTAL_PROXIES - derived_reserve, 1].max
base = base.first(allowed_base) if base.size > allowed_base

# 3a) 统一显示名：地区（实测出口）+ 物理入口（server:port）。
# 名字只由实体本身决定，同一实体跨订阅批次保持一致；订阅原名与 #n 别名
# 全部替换掉，并同步所有组引用与静态国家组名单。
label_rename = {}
label_used = {}
base.each do |p|
  next unless p.is_a?(Hash)
  key = "#{p['server'].to_s.downcase}:#{p['port']}"
  label = NODE_LABELS[key] || "🌐 待测 #{key}"
  if label_used.key?(label)
    label_used[label] += 1
    label = "#{label} ##{label_used[label]}"
  else
    label_used[label] = 1
  end
  old = p['name']
  label_rename[old] = label if old != label
  p['name'] = label
end
(cfg['proxy-groups'] || []).each do |g|
  g['proxies'] = g['proxies'].map { |n| label_rename.fetch(n, n) } if g['proxies'].is_a?(Array)
end
COUNTRY_GROUPS.each do |spec|
  spec['nodes'] = spec['nodes'].map { |n| label_rename.fetch(n, n) } if spec['nodes'].is_a?(Array)
end

proxy_names = base.map { |p| p.is_a?(Hash) ? p['name'] : p }

# 自建组必须按本工具实际生成的名称精确识别，不能用“优选/专线/智能”等关键词，
# 否则会静默删除用户或订阅里的合法策略组（例如“智能选择”“香港专线”）。
MANAGED_NAMES = ([FALLBACK_GROUP, SMART_GROUP] +
                 REGION_LINES.map { |s| s['name'] } +
                 MANAGED_COUNTRY_NAMES).compact.uniq.freeze
def managed?(name, _proxy_names)
  MANAGED_NAMES.include?(name.to_s)
end

# 4) 均匀取模板：必须先筛出真正的 WS 候选，再在候选集合上抽样。
# 先按所有节点算步长会在固定下标恰好都是非WS时漏掉全部可用模板。
ws_candidates = base.select { |p| p.is_a?(Hash) && p['ws-opts'] }
templates = if ws_candidates.size <= TEMPLATE_COUNT
  ws_candidates
else
  (0...TEMPLATE_COUNT).map do |j|
    ws_candidates[(j * ws_candidates.size / TEMPLATE_COUNT).floor]
  end.uniq
end

derived = []
region_built = []
REGION_LINES.each do |spec|
  members = []
  templates.each_with_index do |tpl, j|
    p = Marshal.load(Marshal.dump(tpl))
    p['name'] = format('%s-%02d', spec['tag'], j + 1)
    opts = p['ws-opts'] || {}
    raw_path = (opts['path'] || '/').to_s
    head, sep, tail = raw_path.partition('?')
    prefix = (head.empty? || head == '/') ? '' : head.sub(%r{/\z}, '')
    opts['path'] = "#{prefix}/proxyip=#{spec['domain']}#{sep}#{tail}"
    p['ws-opts'] = opts
    derived << p
    members << p['name']
  end
  next if members.empty?

  existing = cfg['proxy-groups'].find { |g| g['name'] == spec['name'] }
  attrs = { 'type' => GROUP_TYPE, 'url' => REGION_HEALTH,
            'interval' => GROUP_INTERVAL, 'tolerance' => GROUP_TOLERANCE,
            'proxies' => members }
  if existing
    existing.merge!(attrs)
  else
    cfg['proxy-groups'] << { 'name' => spec['name'] }.merge(attrs)
  end
  region_built << spec['name']
end
cfg['proxies'] = base + derived

# 4b) 动态兜底组（成员 = 订阅全部原始节点，永不失效）
fallback_built = false
unless proxy_names.empty?
  fallback_built = true
  existing = cfg['proxy-groups'].find { |g| g['name'] == FALLBACK_GROUP }
  attrs = { 'type' => GROUP_TYPE, 'url' => HEALTH, 'interval' => 600,
            'lazy' => true, 'tolerance' => 100, 'proxies' => proxy_names.dup }
  if existing
    existing.merge!(attrs)
  else
    cfg['proxy-groups'] << { 'name' => FALLBACK_GROUP }.merge(attrs)
  end
end

# 5) 订阅自带的自动组（自动选择 / 故障转移 / 负载均衡）
# 成员按「当前全部可用实体」重建：订阅原组只引用单批订阅的节点名，
# 订阅换 IP 后大半引用失效（内核会自动丢弃），会漏掉历史池补回的可用实体。
# 只要实体通过本轮验证就入组，数量允许超过单批订阅数；最终实体总数由
# clash-guard-required-config.json 的 max_total_proxies 封顶（Ruby / JS / plan 同口径）。
# select 组（含用户手动选择）与自建组不受影响。
AUTO_GROUP_TYPES = %w[url-test fallback load-balance].freeze
groups = cfg['proxy-groups'] || []
groups.each do |g|
  next if managed?(g['name'], proxy_names)
  g['url'] = HEALTH if g['url'] == 'http://www.gstatic.com/generate_204'
  next unless AUTO_GROUP_TYPES.include?(g['type'])
  g['proxies'] = proxy_names.dup
end

# 6) 旧静态国家组（回退选项，成员名失效时自动跳过）
legacy_built = []
COUNTRY_GROUPS.each do |spec|
  available = spec['nodes'].select { |n| proxy_names.include?(n) }
  next if available.empty?
  existing = groups.find { |g| g['name'] == spec['name'] }
  attrs = { 'type' => GROUP_TYPE, 'url' => HEALTH,
            'interval' => GROUP_INTERVAL, 'tolerance' => GROUP_TOLERANCE,
            'proxies' => available }
  if existing
    existing.merge!(attrs)
  else
    groups << { 'name' => spec['name'] }.merge(attrs)
  end
  legacy_built << spec['name']
end

# 6b) 智能出口：美国组按延迟实时选最快作第一优先；若「组」这一层短暂误报
# Error，继续逐个尝试已验证的美国实体；只有美国组和全部美国实体都不可用，
# 才落到其他国家兜底。这样不会出现美国具体节点明明可用，却因嵌套组一次
# 健康检查超时而直接切到英国/新加坡的情况。
smart_built = false
unless proxy_names.empty?
  smart_built = true
  us_spec = COUNTRY_GROUPS.find { |g| g['loc'] == 'US' }
  us_nodes = ((us_spec || {})['nodes'] || []).select { |n| proxy_names.include?(n) }
  attrs = if !us_nodes.empty? && us_spec
    us_group = groups.find { |g| g['name'] == us_spec['name'] }
    if us_group
      us_group.merge!('type' => GROUP_TYPE, 'url' => HEALTH, 'interval' => 300,
                      'lazy' => true,
                      'tolerance' => [GROUP_TOLERANCE, 100].max, 'proxies' => us_nodes)
    end
    non_us_backup = proxy_names.reject { |n| us_nodes.include?(n) }
    { 'type' => 'fallback', 'url' => HEALTH, 'interval' => 317, 'lazy' => true,
      'proxies' => [us_spec['name']] + us_nodes + non_us_backup }
  else
    { 'type' => GROUP_TYPE, 'url' => HEALTH, 'interval' => GROUP_INTERVAL,
      'tolerance' => GROUP_TOLERANCE, 'proxies' => proxy_names.dup }
  end
  idx = groups.index { |g| g['name'] == SMART_GROUP }
  smart = { 'name' => SMART_GROUP }.merge(attrs)
  idx ? groups[idx] = smart : groups << smart
end

# 7) 自建组排序：智能出口 -> 全局兜底 -> 旧静态组 -> 订阅原组
ordered_names = []
ordered_names << SMART_GROUP if smart_built
ordered_names << FALLBACK_GROUP if fallback_built
ordered_names << DEFAULT_REGION if region_built.include?(DEFAULT_REGION)
(region_built + legacy_built).each { |n| ordered_names << n unless ordered_names.include?(n) }
by_name = groups.each_with_object({}) { |g, h| h[g['name']] = g }
groups = ordered_names.map { |n| by_name[n] }.compact +
         groups.reject { |g| managed?(g['name'], proxy_names) }

# 8) 自建组作为 selector 候选置顶；具体节点（含派生节点）保留，可手动钉死
groups.each do |g|
  next unless g['type'] == 'select' && SELECTORS.include?(g['name']) && g['proxies']
  rest = g['proxies'].reject { |p| managed?(p, proxy_names) }
  g['proxies'] = ordered_names + rest
end

# 9) 国内域名走国内 DNS
cfg['dns'] ||= {}
cfg['dns']['nameserver-policy'] ||= {}
cfg['dns']['nameserver-policy']['geosite:cn'] = ['223.5.5.5', '119.29.29.29']
cfg['dns']['direct-nameserver'] = ['223.5.5.5', '119.29.29.29']

cfg['rules'] = rules
cfg['proxy-groups'] = groups
File.write(dst, cfg.to_yaml)

puts "输入规则 #{YAML.load_file(src)['rules'].size} 条 -> 输出 #{rules.size} 条"
puts "输入节点 #{raw.size} 个 -> 输出 #{cfg['proxies'].size} 个（派生 #{derived.size}）"
puts "输入策略组 #{YAML.load_file(src)['proxy-groups'].size} 组 -> 输出 #{groups.size} 组"
puts "地区专线组 (#{region_built.size}): #{region_built.join(' | ')}"
puts "selector 候选首位: #{ordered_names.first || '(无)'}（不改 profiles.yaml 的实际默认选择）"
puts "已写入: #{dst}"
