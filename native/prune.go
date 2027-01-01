package main

import (
	"context"
	"fmt"
	"net/http"
	"os"
	"strings"
	"time"
)

func hostOnline() bool {
	cl := &http.Client{Transport: &http.Transport{Proxy: nil}, Timeout: 5 * time.Second}
	for _, u := range []string{"https://www.baidu.com", "https://www.cloudflare.com/cdn-cgi/trace"} {
		r, e := cl.Get(u)
		if e == nil {
			r.Body.Close()
			if r.StatusCode/100 == 2 {
				return true
			}
		}
	}
	return false
}
func prune(force, dry bool) {
	defer lock(join(work, ".safe-country-update.lock"))()
	c := mainCtrl()
	if !c.alive() {
		return
	}
	ps := c.proxies()
	ents := 0
	bad := map[string]bool{}
	for n, v := range ps {
		it := obj(v)
		if _, ok := it["all"]; ok || has([]string{"Direct", "Reject", "RejectDrop", "Pass", "Compatible", "PassRule"}, txt(it["type"])) {
			continue
		}
		ents++
		if it["alive"] == false {
			bad[n] = true
		}
	}
	wp := join(st, "dead-node-watch.json")
	if len(bad) == 0 {
		if !dry {
			atomic(wp, jsonb(M{}), 0600)
		}
		return
	}
	if len(bad)*100 > ents*40 || !hostOnline() {
		return
	}
	if _, e := trace(context.Background(), mixed()); e != nil {
		return
	}
	rp := join(verge, "clash-verge.yaml")
	raw := read(rp)
	base := yamlMap(rp)
	defs := map[string]M{}
	for _, p := range objs(base["proxies"]) {
		defs[txt(p["name"])] = p
	}
	prev := state(wp)
	obs := M{}
	dead := map[string]bool{}
	for n := range bad {
		p := defs[n]
		if p == nil {
			continue
		}
		key := fp(p)
		i := 1
		if old := obj(prev[n]); txt(old["fingerprint"]) == key {
			i += num(old["count"])
		}
		obs[n] = M{"fingerprint": key, "count": i}
		if force || i >= 3 {
			dead[n] = true
		}
	}
	if !dry {
		atomic(wp, jsonb(obs), 0600)
	}
	for _, v := range ps {
		delete(dead, txt(obj(v)["now"]))
	}
	for _, g := range objs(base["proxy-groups"]) {
		members := strs(g["proxies"])
		left := 0
		for _, n := range members {
			if !dead[n] {
				left++
			}
		}
		floor := 1
		if g["name"] == group("US") {
			floor = 3
		}
		if left < floor {
			for _, n := range members {
				delete(dead, n)
			}
		}
	}
	if dry || len(dead) == 0 {
		fmt.Printf("本轮清理候选 %d 个\n", len(dead))
		return
	}
	a := active()
	orig := read(a.js)
	js := string(orig)
	oldgroups := state(join(work, "country-groups.json"))
	if oldgroups["verified_only"] != true {
		fail("缺少经验证的快照，不执行清理")
	}
	tombs := blockArray(js, "PRUNED PROXIES", "PRUNED_PROXIES")
	tmap := map[string]bool{}
	for _, p := range tombs {
		tmap[fp(p)] = true
	}
	fps := map[string]bool{}
	for n := range dead {
		k := fp(defs[n])
		fps[k] = true
		if !tmap[k] {
			tombs = append(tombs, defs[n])
		}
	}
	pools := blockArray(js, "POOL PROXIES", "POOL_PROXIES")
	byName := map[string]M{}
	for _, p := range pools {
		byName[txt(p["name"])] = p
	}
	selected := []*candidate{}
	for _, g := range objs(oldgroups["groups"]) {
		for _, n := range strs(g["nodes"]) {
			if p := byName[n]; p != nil && !fps[fp(p)] {
				selected = append(selected, &candidate{Key: fp(p), Name: n, Proxy: p, Loc: txt(g["loc"])})
			}
		}
	}
	js = replace(js, "PRUNED PROXIES", assignment("PRUNED_PROXIES", tombs))
	js, out, groups := project(js, selected, yamlMap(a.sub), base)
	pr := state(join(st, "pruned-nodes.json"))
	records := objs(pr["nodes"])
	known := map[string]bool{}
	for _, e := range records {
		known[txt(e["fingerprint"])] = true
	}
	for n := range dead {
		key := fp(defs[n])
		if !known[key] {
			records = append(records, M{"name": n, "fingerprint": key, "pruned_at": time.Now().Format(time.DateTime), "successful_maintenance_count": 0})
		}
		delete(obs, n)
	}
	pr["nodes"] = records
	dir := must(os.MkdirTemp("", "guard-prune-*"))
	defer os.RemoveAll(dir)
	tmp := join(dir, "candidate.json")
	atomic(tmp, jsonb(out), 0600)
	checkKernel(kernel(), tmp, verge)
	pc := choices(c)
	if !bytesSame(rp, raw) || !bytesSame(a.js, orig) {
		panic(errDeferred)
	}
	ck(commit([]change{{rp, jsonb(out), 0600}, {a.js, []byte(js), 0600}, {join(work, "country-groups.json"), jsonb(groups), 0600}, {join(st, "pruned-nodes.json"), jsonb(pr), 0600}, {wp, jsonb(obs), 0600}}, join(st, "prune-backups", "current"), func() {
		c.reload(rp)
		restoreChoice(c, pc, groups, true)
		ok := false
		for i := 0; i < 3; i++ {
			if _, e := trace(context.Background(), mixed()); e == nil {
				ok = true
			}
		}
		if !ok {
			fail("清理后出口不可用")
		}
	}, func() { c.reload(rp); restoreChoice(c, pc, oldgroups, false) }))
	logf("清理完成：软删除 %d 个节点", len(dead))
}
func parseDate(v any) time.Time {
	for _, layout := range []string{time.RFC3339, time.DateTime, "2006-01-02T15:04:05"} {
		if t, e := time.ParseInLocation(layout, txt(v), time.Local); e == nil {
			return t
		}
	}
	return time.Now()
}
func lifecycle(js string, pool, pruned M, all []*candidate, restored map[string]bool, full bool) (string, M) {
	tombs := blockArray(js, "PRUNED PROXIES", "PRUNED_PROXIES")
	known := map[string]M{}
	for _, p := range tombs {
		known[fp(p)] = p
	}
	records := objs(pruned["nodes"])
	tracked := map[string]bool{}
	for _, r := range records {
		tracked[txt(r["fingerprint"])] = true
	}
	for k, p := range known {
		if !tracked[k] {
			records = append(records, M{"name": p["name"], "fingerprint": k, "pruned_at": time.Now().Format(time.DateTime)})
		}
	}
	current := map[string]bool{}
	tried := map[string]bool{}
	for _, n := range all {
		if n.Current {
			current[n.Key] = true
		}
		if n.Tried {
			tried[n.Key] = true
		}
	}
	keep := []M{}
	for _, r := range records {
		k := txt(r["fingerprint"])
		if restored[k] {
			delete(known, k)
			continue
		}
		if full || tried[k] {
			r["successful_maintenance_count"] = num(r["successful_maintenance_count"]) + 1
			if r["pool_entity_purged_at"] == nil && num(r["successful_maintenance_count"]) >= 4 && time.Since(parseDate(r["pruned_at"])) >= 30*24*time.Hour {
				r["pool_entity_purged_at"] = time.Now().Format(time.DateTime)
				nodes := []M{}
				for _, n := range objs(pool["nodes"]) {
					if txt(n["fingerprint"]) != k {
						nodes = append(nodes, n)
					}
				}
				pool["nodes"] = nodes
			}
			if current[k] {
				delete(r, "subscription_absent_since")
			} else if r["subscription_absent_since"] == nil {
				r["subscription_absent_since"] = time.Now().Format(time.DateTime)
			}
			if r["pool_entity_purged_at"] != nil && r["subscription_absent_since"] != nil && time.Since(parseDate(r["subscription_absent_since"])) >= 30*24*time.Hour {
				delete(known, k)
				continue
			}
		}
		keep = append(keep, r)
	}
	defs := []M{}
	for _, k := range keys(known) {
		defs = append(defs, known[k])
	}
	pruned["nodes"] = keep
	pruned["updated_at"] = time.Now().Format(time.DateTime)
	return replace(js, "PRUNED PROXIES", assignment("PRUNED_PROXIES", defs)), pruned
}
func poolEdit(prefix string, allow bool) {
	defer lock(join(work, ".safe-country-update.lock"))()
	p := loadPool()
	nodes := objs(p["nodes"])
	excluded := strs(p["excluded_fingerprints"])
	matches := map[string]bool{}
	for _, e := range nodes {
		k := txt(e["fingerprint"])
		if txt(e["name"]) == prefix || strings.HasPrefix(k, prefix) {
			matches[k] = true
		}
	}
	if allow {
		for _, k := range excluded {
			if strings.HasPrefix(k, prefix) {
				matches[k] = true
			}
		}
	}
	if prefix == "" || len(matches) != 1 {
		fail("请提供唯一的指纹前缀或精确节点名")
	}
	k := keys(matches)[0]
	kept := []M{}
	for _, e := range nodes {
		if allow || txt(e["fingerprint"]) != k {
			kept = append(kept, e)
		}
	}
	ex := []string{}
	for _, v := range excluded {
		if v != k {
			ex = append(ex, v)
		}
	}
	if !allow {
		ex = append(ex, k)
	}
	p["nodes"] = kept
	p["excluded_fingerprints"] = ex
	atomic(poolFile(), jsonb(p), 0600)
}
