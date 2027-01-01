package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

func group(loc string) string {
	names := map[string]string{"US": "美国", "GB": "英国", "SG": "新加坡", "JP": "日本", "HK": "中国香港", "TW": "中国台湾", "MO": "中国澳门", "KR": "韩国", "CA": "加拿大", "DE": "德国", "AU": "澳大利亚", "FR": "法国", "NL": "荷兰", "IN": "印度", "BR": "巴西", "RU": "俄罗斯", "CH": "瑞士", "IT": "意大利", "ES": "西班牙", "FI": "芬兰", "MY": "马来西亚", "TH": "泰国", "VN": "越南", "ID": "印度尼西亚", "PH": "菲律宾", "AE": "阿联酋"}
	label := names[loc]
	if label == "" {
		label = loc
	}
	flag := loc
	if loc == "HK" || loc == "TW" || loc == "MO" {
		flag = "CN"
	}
	if !validLoc.MatchString(flag) {
		fail("无效地区码")
	}
	return string([]rune{rune(flag[0]-'A') + 0x1f1e6, rune(flag[1]-'A') + 0x1f1e6}) + " " + label + "优选"
}
func poolFile() string { return join(work, "node-pool.json") }
func loadPool() M {
	p := poolFile()
	if !exists(p) {
		return M{"nodes": []M{}}
	}
	m := state(p)
	if _, ok := m["nodes"].([]any); !ok {
		fail("历史池结构损坏，拒绝覆盖")
	}
	return m
}
func evolve(all []*candidate, pool M) M {
	entries := map[string]M{}
	regs := map[string]bool{}
	for _, k := range strs(pool["regions_seen"]) {
		regs[k] = true
	}
	for _, e := range objs(pool["nodes"]) {
		entries[txt(e["fingerprint"])] = e
		if k := txt(e["loc"]); k != "" {
			regs[k] = true
		}
	}
	current, good := 0, 0
	for _, n := range all {
		if n.Current {
			current++
			if n.Qualified {
				good++
			}
		}
	}
	ex := strs(pool["excluded_fingerprints"])
	for _, n := range all {
		if !n.Tried || has(ex, n.Key) {
			continue
		}
		e := entries[n.Key]
		if n.Qualified {
			regs[n.Loc] = true
			if e != nil || (n.Delay > 0 && n.Delay <= 300) {
				entries[n.Key] = M{"name": n.Name, "proxy": n.Proxy, "fingerprint": n.Key, "loc": n.Loc, "delay_ms": n.Delay, "last_verified_at": time.Now().Unix(), "consecutive_failures": 0}
			}
		} else if e != nil && good > 0 && good*4 >= current {
			e["consecutive_failures"] = num(e["consecutive_failures"]) + 1
			if num(e["consecutive_failures"]) >= 3 {
				delete(entries, n.Key)
			}
		}
	}
	list := []M{}
	for _, k := range keys(entries) {
		list = append(list, entries[k])
	}
	pool["nodes"] = list
	pool["regions_seen"] = keys(regs)
	pool["updated_at"] = time.Now().Format(time.DateTime)
	return pool
}
func assignment(k string, v any) string { return "var " + k + " = " + string(jsonb(v)) + ";" }
func blockArray(js, key, variable string) []M {
	b := blocks(js)[key]
	prefix := "/* BEGIN AUTO " + key + " */"
	suffix := "/* END AUTO " + key + " */"
	b = strings.TrimSpace(strings.TrimSuffix(strings.TrimPrefix(b, prefix), suffix))
	prefix = "var " + variable + " = "
	if !strings.HasPrefix(b, prefix) || !strings.HasSuffix(b, ";") {
		fail("规则区块损坏: " + key)
	}
	var out []M
	ck(json.Unmarshal([]byte(strings.TrimSuffix(strings.TrimPrefix(b, prefix), ";")), &out))
	if out == nil {
		fail("节点定义数组无效")
	}
	return out
}
func project(js string, selected []*candidate, sub, base M) (string, M, M) {
	if len(selected) == 0 {
		fail("没有通过两轮出口验证且符合延迟要求的节点（优先 <200 ms，缺额最多 300 ms），保留原配置")
	}
	by := map[string][]string{}
	defs := []M{}
	labels := M{}
	for _, n := range selected {
		by[n.Loc] = append(by[n.Loc], n.Name)
		defs = append(defs, n.Proxy)
		ep := strings.ToLower(txt(n.Proxy["server"])) + ":" + txt(n.Proxy["port"])
		if labels[ep] == nil {
			labels[ep] = strings.TrimSuffix(group(n.Loc), "优选") + " " + ep
		}
	}
	gs := []M{}
	for _, k := range keys(by) {
		gs = append(gs, M{"name": group(k), "loc": k, "nodes": by[k]})
	}
	js = replace(js, "COUNTRY GROUPS", strings.Join([]string{assignment("MAX_TOTAL_PROXIES", max(50, len(selected))), assignment("USE_VERIFIED_POOL", true), assignment("COUNTRY_GROUPS", gs), assignment("NODE_LABELS", labels), assignment("DEFAULT_GROUP", smart), assignment("SMART_GROUP", smart)}, "\n"))
	js = replace(js, "POOL PROXIES", assignment("POOL_PROXIES", defs))
	cfg := decode(jsonb(base))
	for _, k := range []string{"proxy-groups", "rules", "proxies"} {
		if v, ok := sub[k]; ok {
			cfg[k] = v
		}
	}
	out := render(js, cfg)
	regs := state(join(work, "country-groups.json"))
	names := strs(regs["managed_group_names"])
	for _, k := range keys(by) {
		if !has(names, group(k)) {
			names = append(names, group(k))
		}
	}
	return js, out, M{"groups": gs, "labels": labels, "managed_group_names": names, "smart_group": smart, "default_group": smart, "verified_only": true, "sampled_at": time.Now().Format(time.DateTime)}
}

type change struct {
	path string
	data []byte
	mode os.FileMode
}
type saved struct {
	change
	present bool
}

func commit(ch []change, backup string, check func(), undo func()) (e error) {
	ck(os.MkdirAll(backup, 0700))
	prior := []saved{}
	for i, c := range ch {
		if info, err := os.Lstat(c.path); err == nil {
			if !info.Mode().IsRegular() {
				fail("拒绝替换非普通文件")
			}
			v := saved{change{c.path, read(c.path), info.Mode().Perm()}, true}
			atomic(join(backup, fmt.Sprintf("%02d-%s", i, filepath.Base(c.path))), v.data, 0600)
			prior = append(prior, v)
		} else if os.IsNotExist(err) {
			prior = append(prior, saved{change: change{path: c.path}})
		} else {
			panic(err)
		}
	}
	wrote := 0
	e = safe(func() {
		for _, c := range ch {
			atomic(c.path, c.data, c.mode)
			wrote++
		}
		check()
	})
	if e != nil && wrote > 0 {
		var rollback error
		for i := wrote - 1; i >= 0; i-- {
			p := prior[i]
			rollback = errors.Join(rollback, safe(func() {
				if !p.present {
					ck(os.Remove(p.path))
				} else {
					atomic(p.path, p.data, p.mode)
				}
			}))
		}
		rollback = errors.Join(rollback, safe(undo))
		if rollback != nil {
			return fmt.Errorf("%w；回滚未全部完成：%v", e, rollback)
		}
	}
	return e
}
func choices(ctrl controller) map[string]string {
	p := ctrl.proxies()
	r := map[string]string{}
	for _, g := range append([]string{smart}, selectors...) {
		r[g] = txt(obj(p[g])["now"])
	}
	return r
}
func restoreChoice(c controller, prev map[string]string, groups M, strict bool) {
	ps := c.proxies()
	if strict {
		menu := obj(ps[smart])
		opts := strs(menu["all"])
		first := fallback
		for _, g := range objs(groups["groups"]) {
			if !has(opts, txt(g["name"])) {
				fail("智能出口缺少本轮地区")
			}
			if g["loc"] == "US" {
				first = txt(g["name"])
			}
		}
		if menu["type"] != "Selector" || len(opts) == 0 || opts[0] != first || !has(opts, fallback) {
			fail("智能出口菜单校验失败")
		}
	}
	for _, g := range objs(groups["groups"]) {
		n := txt(g["name"])
		m := obj(ps[n])
		if strict && (m["type"] != "URLTest" || len(strs(m["all"])) == 0) {
			fail("新地区组未加载: " + n)
		}
	}
	for _, g := range append([]string{smart}, selectors...) {
		m := obj(ps[g])
		opts := strs(m["all"])
		if len(opts) == 0 {
			if strict {
				fail("缺少选择组: " + g)
			}
			continue
		}
		v := prev[g]
		if !has(opts, v) {
			if !strict {
				continue
			}
			v = smart
			if g == smart {
				v = opts[0]
			}
		}
		if !has(opts, v) {
			fail("智能出口不在可选列表")
		}
		if txt(m["now"]) != v {
			c.set(g, v)
		}
	}
}
func mixed() int {
	p := join(verge, "config.yaml")
	if exists(p) {
		if n := num(yamlMap(p)["mixed-port"]); n > 0 && n < 65536 {
			return n
		}
	}
	return 7897
}
func maintenance(full bool) {
	defer lock(join(work, ".safe-country-update.lock"))()
	c := mainCtrl()
	if !c.alive() {
		panic(errDeferred)
	}
	a := active()
	if expected := os.Getenv("CLASH_GUARD_EXPECT_SUB"); expected != "" && expected != a.sub {
		panic(errDeferred)
	}
	runtimeFile := join(verge, "clash-verge.yaml")
	subRaw := read(a.sub)
	runtimeRaw := read(runtimeFile)
	jsRaw := read(a.js)
	pfRaw := read(join(verge, "profiles.yaml"))
	stable := func() bool {
		return bytesSame(a.sub, subRaw) && bytesSame(runtimeFile, runtimeRaw) && bytesSame(a.js, jsRaw) && bytesSame(join(verge, "profiles.yaml"), pfRaw)
	}
	if full && a.remote != "" {
		u, e := url.Parse(a.remote)
		if e == nil && (u.Scheme == "https" || u.Scheme == "http") {
			cl := http.Client{Timeout: 90 * time.Second, Transport: &http.Transport{Proxy: nil}}
			resp, e := cl.Get(a.remote)
			if e == nil {
				defer resp.Body.Close()
				if resp.StatusCode == 200 {
					b := must(io.ReadAll(io.LimitReader(resp.Body, 32<<20)))
					var m M
					if len(b) < 32<<20 && yamlDecode(b, &m) == nil && len(arr(m["proxies"])) > 0 {
						maintenanceData(a, c, full, b, runtimeRaw, jsRaw, stable)
						return
					}
				}
			}
			logf("远程订阅更新未成功，使用本机订阅")
		}
	}
	maintenanceData(a, c, full, subRaw, runtimeRaw, jsRaw, stable)
}
func bytesSame(p string, b []byte) bool { x, e := os.ReadFile(p); return e == nil && sum(x) == sum(b) }
func maintenanceData(a profile, c controller, full bool, sb, rb, jb []byte, stable func() bool) {
	var sub, base M
	ck(yamlDecode(sb, &sub))
	ck(yamlDecode(rb, &base))
	pool := loadPool()
	all := candidates(sub, pool)
	if len(all) == 0 {
		fail("订阅和历史候选为空")
	}
	duration := time.Duration(max(90, len(all))) * time.Minute
	ctx, cancel := context.WithTimeout(context.Background(), duration)
	defer cancel()
	dir := must(os.MkdirTemp("", "clash-guard-isolated-*"))
	defer os.RemoveAll(dir)
	k := kernel()
	p := startProbe(ctx, all, dir, k)
	var selected []*candidate
	func() {
		defer p.stop()
		end := make(chan struct{})
		defer close(end)
		go func() {
			tick := time.NewTicker(5 * time.Second)
			defer tick.Stop()
			for {
				select {
				case <-end:
					return
				case <-ctx.Done():
					return
				case <-tick.C:
					if !stable() || !c.alive() {
						cancel()
						return
					}
				}
			}
		}()
		selected = regional(all, full, func(b []*candidate) { p.batch(ctx, b) })
	}()
	if ctx.Err() != nil || !stable() || !c.alive() {
		panic(errDeferred)
	}
	js := string(jb)
	restored := map[string]bool{}
	for _, n := range selected {
		restored[n.Key] = true
	}
	pool = evolve(all, pool)
	js, pruned := lifecycle(js, pool, state(join(st, "pruned-nodes.json")), all, restored, full)
	js, out, groups := project(js, selected, sub, base)
	tmp := join(dir, "final.json")
	atomic(tmp, jsonb(out), 0600)
	checkKernel(k, tmp, verge)
	prev := choices(c)
	old := state(join(work, "country-groups.json"))
	rpath := join(verge, "clash-verge.yaml")
	mainPath := join(work, ".subscription-trigger-state.json")
	main := state(mainPath)
	if main["last_full_at"] == nil {
		main["last_full_at"] = main["last_success_at"]
	}
	main["hash"] = sum(sb)
	main["last_success_at"] = time.Now().Unix()
	if full {
		main["last_full_at"] = main["last_success_at"]
	}
	tried := 0
	for _, n := range all {
		if n.Tried {
			tried++
		}
	}
	changes := []change{{a.js, []byte(js), 0600}, {rpath, jsonb(out), 0600}, {join(work, "country-groups.json"), jsonb(groups), 0600}, {poolFile(), jsonb(pool), 0600}, {join(st, "pruned-nodes.json"), jsonb(pruned), 0600}, {mainPath, jsonb(main), 0600}}
	if !bytesSame(a.sub, sb) {
		changes = append(changes, change{a.sub, sb, 0600})
	}
	if !stable() || !c.alive() {
		panic(errDeferred)
	}
	ck(commit(changes, join(verge, "backup-safe-current"), func() {
		c.reload(rpath)
		restoreChoice(c, prev, groups, true)
		ok := 0
		for i := 0; i < 5; i++ {
			if _, e := trace(ctx, mixed()); e == nil {
				ok++
			}
		}
		if ok < 3 {
			fail("重载后出口复核不足 3/5")
		}
		ps := c.proxies()
		kept := 0
		for g, v := range prev {
			m := obj(ps[g])
			if v != "" && has(strs(m["all"]), v) {
				if txt(m["now"]) != v {
					fail("重载后有效手选未保留，执行回滚")
				}
				kept++
			}
		}
		logf("重载后出口复核 %d/5；有效原选择已保留 %d 个", ok, kept)
	}, func() { c.reload(rpath); restoreChoice(c, prev, old, false) }))
	logf("提交成功，实测 %d/%d，选入 %d，地区 %d；内核重载已确认", tried, len(all), len(selected), len(objs(groups["groups"])))
}
func sortedEntries(pool M) []M {
	v := objs(pool["nodes"])
	sort.SliceStable(v, func(i, j int) bool { return txt(v[i]["loc"]) < txt(v[j]["loc"]) })
	return v
}
