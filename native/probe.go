package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os/exec"
	"regexp"
	"runtime"
	"sort"
	"strings"
	"sync"
	"time"
)

var testURL = "https://www.cloudflare.com/cdn-cgi/trace"
var delayURL = "https://www.gstatic.com/generate_204"
var roundGap = 8 * time.Second

type candidate struct {
	Key, Name, Prior string
	Proxy, Entry     M
	Current          bool
	Loc, Reason      string
	Delay            int
	Tried, Qualified bool
}

func candidates(sub, pool M) []*candidate {
	all := []*candidate{}
	seen := map[string]bool{}
	names := map[string]bool{"DIRECT": true, "REJECT": true, "GLOBAL": true}
	for i := 0; i < 3; i++ {
		names[lane(i)] = true
	}
	add := func(p, e M, current bool) {
		key := fp(p)
		if seen[key] {
			return
		}
		seen[key] = true
		p = decode(jsonb(p))
		n := txt(p["name"])
		if names[n] || n == "" {
			n = "入口-" + key[:12]
			for names[n] {
				n += "_"
			}
		}
		p["name"] = n
		names[n] = true
		all = append(all, &candidate{Key: key, Name: n, Proxy: p, Entry: e, Current: current, Prior: txt(e["loc"])})
	}
	for _, p := range objs(sub["proxies"]) {
		add(p, nil, true)
	}
	ex := strs(pool["excluded_fingerprints"])
	for _, e := range objs(pool["nodes"]) {
		p := obj(e["proxy"])
		if p == nil || fp(p) != txt(e["fingerprint"]) {
			fail("历史池实体指纹不匹配，未覆盖")
		}
		if !has(ex, fp(p)) {
			add(p, e, false)
		}
	}
	return all
}
func fast(n *candidate) bool { return n.Qualified && n.Delay > 0 && n.Delay < 200 }
func regional(all []*candidate, full bool, test func([]*candidate)) []*candidate {
	curr := []*candidate{}
	queues := map[string][]*candidate{}
	counts := map[string]int{}
	used := map[string]int{}
	accept := func(batch []*candidate) {
		if len(batch) == 0 {
			return
		}
		test(batch)
		for _, n := range batch {
			if fast(n) {
				counts[n.Loc]++
			}
		}
	}
	for _, n := range all {
		if n.Current {
			curr = append(curr, n)
		} else {
			queues[n.Prior] = append(queues[n.Prior], n)
		}
	}
	accept(curr)
	for _, q := range queues {
		sort.SliceStable(q, func(i, j int) bool {
			a, b := q[i].Entry, q[j].Entry
			if num(a["consecutive_failures"]) != num(b["consecutive_failures"]) {
				return num(a["consecutive_failures"]) < num(b["consecutive_failures"])
			}
			d := func(e M) int {
				v := num(e["delay_ms"])
				if v < 1 {
					return 999999
				}
				return v
			}
			if d(a) != d(b) {
				return d(a) < d(b)
			}
			return epoch(a["last_verified_at"]) > epoch(b["last_verified_at"])
		})
	}
	for {
		batch := []*candidate{}
		for _, k := range keys(queues) {
			q := queues[k]
			size := len(q)
			if !full {
				if k == "" {
					continue
				}
				size = min(size, 5-counts[k], 20-used[k])
			}
			if size > 0 {
				batch = append(batch, q[:size]...)
				queues[k] = q[size:]
				used[k] += size
			}
		}
		if len(batch) == 0 {
			break
		}
		accept(batch)
	}
	selected := []*candidate{}
	counts = map[string]int{}
	for _, n := range curr {
		if fast(n) {
			selected = append(selected, n)
			counts[n.Loc]++
		}
	}
	hist := []*candidate{}
	for _, n := range all {
		if !n.Current && fast(n) {
			hist = append(hist, n)
		}
	}
	sort.SliceStable(hist, func(i, j int) bool { return hist[i].Delay < hist[j].Delay })
	for _, n := range hist {
		if counts[n.Loc] < 5 {
			selected = append(selected, n)
			counts[n.Loc]++
		}
	}
	// Only after testing the preferred tier, top up deficient regions from the
	// fastest already-verified 200..300ms candidates. Never displace a fast node.
	var reserve []*candidate
	for _, n := range all {
		if n.Qualified && n.Delay >= 200 && n.Delay <= 300 {
			reserve = append(reserve, n)
		}
	}
	sort.SliceStable(reserve, func(i, j int) bool { return reserve[i].Delay < reserve[j].Delay })
	for _, n := range reserve {
		if counts[n.Loc] < 5 {
			selected = append(selected, n)
			counts[n.Loc]++
		}
	}
	return selected
}
func lane(i int) string { return fmt.Sprintf("CG-LANE-%d", i) }

type isolated struct {
	c     controller
	ports [3]int
	cmd   *exec.Cmd
	done  chan error
}

func startProbe(ctx context.Context, all []*candidate, dir string, k string) *isolated {
	var sockets []net.Listener
	defer func() {
		for _, l := range sockets {
			l.Close()
		}
	}()
	port := func() int {
		l := must(net.Listen("tcp", "127.0.0.1:0"))
		sockets = append(sockets, l)
		return l.Addr().(*net.TCPAddr).Port
	}
	addr := fmt.Sprintf("127.0.0.1:%d", port())
	b := make([]byte, 32)
	_, e := rand.Read(b)
	ck(e)
	secret := hex.EncodeToString(b)
	pr := &isolated{c: ctrl("tcp", addr, secret), done: make(chan error, 1)}
	defs := []M{}
	names := []string{}
	for _, n := range all {
		defs = append(defs, n.Proxy)
		names = append(names, n.Name)
	}
	if len(names) == 0 {
		fail("没有可测试的节点")
	}
	groups, ins := []M{}, []M{}
	for i := 0; i < 3; i++ {
		pr.ports[i] = port()
		groups = append(groups, M{"name": lane(i), "type": "select", "proxies": names})
		ins = append(ins, M{"name": lane(i), "type": "http", "listen": "127.0.0.1", "port": pr.ports[i], "proxy": lane(i)})
	}
	cfg := M{"mode": "rule", "unified-delay": true, "allow-lan": false, "external-controller": addr, "secret": secret, "proxies": defs, "proxy-groups": groups, "listeners": ins, "rules": []string{"MATCH,REJECT"}, "log-level": "silent"}
	p := join(dir, "probe.json")
	atomic(p, jsonb(cfg), 0600)
	exe := join(dir, "clashguard-probe")
	if runtime.GOOS == "windows" {
		exe += ".exe"
	}
	atomic(exe, read(k), 0700)
	for _, l := range sockets {
		l.Close()
	}
	sockets = nil
	cmd := quietChild(exec.CommandContext(ctx, exe, "-d", dir, "-f", p))
	pr.cmd = cmd
	ck(cmd.Start())
	go func() { pr.done <- cmd.Wait() }()
	for i := 0; i < 60; i++ {
		select {
		case <-pr.done:
			fail("隔离内核启动失败")
		default:
		}
		if pr.c.alive() {
			return pr
		}
		time.Sleep(150 * time.Millisecond)
	}
	pr.stop()
	fail("隔离内核未就绪")
	return nil
}
func (p *isolated) stop() {
	if p.cmd.Process != nil {
		p.cmd.Process.Kill()
		<-p.done
	}
	p.c.client.CloseIdleConnections()
}

var validLoc = regexp.MustCompile(`^[A-Z]{2}$`)

func trace(ctx context.Context, port int) (string, error) {
	u, _ := url.Parse(fmt.Sprintf("http://127.0.0.1:%d", port))
	tr := &http.Transport{Proxy: http.ProxyURL(u), DisableKeepAlives: true}
	defer tr.CloseIdleConnections()
	cl := http.Client{Transport: tr, Timeout: 10 * time.Second}
	req, e := http.NewRequestWithContext(ctx, "GET", testURL, nil)
	if e != nil {
		return "", e
	}
	res, e := cl.Do(req)
	if e != nil {
		return "", e
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return "", fmt.Errorf("HTTP %d", res.StatusCode)
	}
	b, e := io.ReadAll(io.LimitReader(res.Body, 32768))
	if e != nil {
		return "", e
	}
	for _, l := range strings.Split(string(b), "\n") {
		v, ok := strings.CutPrefix(strings.TrimSpace(l), "loc=")
		if ok && validLoc.MatchString(v) {
			return v, nil
		}
	}
	return "", fmt.Errorf("无有效出口")
}
func (p *isolated) sample(ctx context.Context, n *candidate, i int) (string, bool) {
	g := lane(i)
	p.c.set(g, n.Name)
	if must(p.c.api("GET", "/proxies/"+url.PathEscape(g), nil))["now"] != n.Name {
		fail("隔离通道切换失败")
	}
	ids := map[string]bool{}
	for _, m := range objs(must(p.c.api("GET", "/connections", nil))["connections"]) {
		ids[txt(m["id"])] = true
	}
	proof := func() bool {
		m, e := p.c.api("GET", "/connections", nil)
		if e != nil {
			return false
		}
		for _, x := range objs(m["connections"]) {
			ch := strs(x["chains"])
			if !ids[txt(x["id"])] && has(ch, g) && has(ch, n.Name) && strings.HasSuffix(txt(obj(x["metadata"])["host"]), ".cloudflare.com") {
				return true
			}
		}
		return false
	}
	out := make(chan string, 1)
	go func() { s, _ := trace(ctx, p.ports[i]); out <- s }()
	tick := time.NewTicker(90 * time.Millisecond)
	defer tick.Stop()
	verified := false
	for {
		select {
		case <-ctx.Done():
			panic(errDeferred)
		case <-tick.C:
			if !verified {
				verified = proof()
			}
		case loc := <-out:
			if loc != "" && !verified {
				vctx, cancel := context.WithTimeout(ctx, 6*time.Second)
				defer cancel()
				proxy, _ := url.Parse(fmt.Sprintf("http://127.0.0.1:%d", p.ports[i]))
				tr := &http.Transport{Proxy: http.ProxyURL(proxy), DisableKeepAlives: true}
				defer tr.CloseIdleConnections()
				done := make(chan struct{})
				go func() {
					defer close(done)
					r, _ := http.NewRequestWithContext(vctx, "GET", "https://speed.cloudflare.com/__down?bytes=20000", nil)
					if resp, e := (&http.Client{Transport: tr}).Do(r); e == nil {
						defer resp.Body.Close()
						<-vctx.Done()
					}
				}()
				for !verified && vctx.Err() == nil {
					verified = proof()
					if !verified {
						select {
						case <-vctx.Done():
						case <-tick.C:
						}
					}
				}
				cancel()
				<-done
			}
			return loc, verified
		}
	}
}
func (p *isolated) batch(ctx context.Context, b []*candidate) {
	for round := 1; round <= 2; round++ {
		var wg sync.WaitGroup
		errs := make(chan error, 3)
		for i := 0; i < 3; i++ {
			wg.Add(1)
			go func(id int) {
				defer wg.Done()
				if e := safe(func() {
					for j := id; j < len(b); j += 3 {
						if ctx.Err() != nil {
							panic(errDeferred)
						}
						n := b[j]
						if n.Reason != "" {
							continue
						}
						n.Tried = true
						loc, ok := p.sample(ctx, n, id)
						if loc == "" {
							n.Reason = "unreachable"
						} else if !ok {
							n.Reason = "chain_unverified"
						} else if round == 2 && n.Loc != loc {
							n.Reason = "drift"
						} else {
							n.Loc = loc
							if round == 2 {
								n.Qualified = true
								q := url.Values{"url": {delayURL}, "timeout": {"5000"}, "expected": {"204"}}
								m, _ := p.c.api("GET", "/proxies/"+url.PathEscape(n.Name)+"/delay?"+q.Encode(), nil)
								n.Delay = num(m["delay"])
							}
						}
					}
				}); e != nil {
					errs <- e
				}
			}(i)
		}
		wg.Wait()
		close(errs)
		for e := range errs {
			panic(e)
		}
		logf("第 %d 轮批次完成：%d 个候选", round, len(b))
		if round == 2 {
			stats := map[string]int{}
			for _, n := range b {
				key := n.Reason
				if key == "" {
					switch {
					case !n.Qualified:
						key = "unverified"
					case n.Delay <= 0:
						key = "delay_missing"
					case n.Delay < 200:
						key = "preferred"
					case n.Delay <= 300:
						key = "reserve"
					default:
						key = "over_300"
					}
				}
				stats[key]++
			}
			logf("两轮探测结果（人数）：%s", jsonb(stats))
		}
		if round == 1 {
			select {
			case <-ctx.Done():
				panic(errDeferred)
			case <-time.After(roundGap):
			}
		}
	}
}
