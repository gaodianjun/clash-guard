package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestRegionQuota(t *testing.T) {
	var all []*candidate
	for i, loc := range []string{"US", "GB", "SG", "JP", "HK", "TW", "DE"} {
		n := 0
		if i == 0 {
			n = 8
		}
		for j := 0; j < n+9; j++ {
			all = append(all, &candidate{Name: fmt.Sprintf("%s%d", loc, j), Prior: loc, Current: j < n, Entry: M{"delay_ms": j + 1}})
		}
	}
	tested := 0
	r := regional(all, false, func(b []*candidate) {
		for _, n := range b {
			tested++
			n.Tried = true
			n.Delay = 100
			n.Loc = n.Prior
			n.Qualified = true
		}
	})
	if len(r) != 38 || tested != 38 {
		t.Fatal(len(r), tested)
	}
	if group("TW") != "🇨🇳 中国台湾优选" {
		t.Fatal(group("TW"))
	}
}
func TestThresholdDrift(t *testing.T) {
	a := []*candidate{}
	for i := 0; i < 28; i++ {
		a = append(a, &candidate{Prior: "US", Entry: M{"delay_ms": i + 1}})
	}
	i := 0
	r := regional(a, false, func(b []*candidate) {
		for _, n := range b {
			i++
			n.Loc = "HK"
			n.Delay = 199
			if i > 2 {
				n.Delay = 200
			}
			n.Qualified = true
		}
	})
	if i != 20 || len(r) != 5 || r[0].Loc != "HK" || r[1].Delay != 199 || r[2].Delay != 200 {
		t.Fatal(i, len(r))
	}
}
func TestReserveBoundaries(t *testing.T) {
	all := []*candidate{}
	for _, d := range []int{301, 300, 0, 299, 200, 199} {
		all = append(all, &candidate{Current: true, Loc: "US", Delay: d, Qualified: true})
	}
	all = append(all, &candidate{Current: true, Loc: "US", Delay: 150, Qualified: false})
	got := regional(all, false, func([]*candidate) {})
	want := []int{199, 200, 299, 300}
	if len(got) != len(want) {
		t.Fatal(len(got))
	}
	for i, n := range got {
		if n.Delay != want[i] {
			t.Fatal(i, n.Delay)
		}
	}
}
func TestRollback(t *testing.T) {
	d := t.TempDir()
	orig := join(d, "old")
	fresh := join(d, "new")
	atomic(orig, []byte("A"), 0600)
	undone := false
	e := commit([]change{{orig, []byte("B"), 0600}, {fresh, []byte("C"), 0600}}, join(d, "backup"), func() { fail("server rejected") }, func() { undone = true })
	if e == nil || !undone || string(read(orig)) != "A" || exists(fresh) {
		t.Fatal("partial commit")
	}
}
func TestCompatPool(t *testing.T) {
	defer func() {
		if recover() == nil {
			t.Fatal("bad historical identity accepted")
		}
	}()
	candidates(M{}, M{"nodes": []M{{"fingerprint": "bad", "proxy": M{"name": "x"}}}})
}
func TestProtectCustomScript(t *testing.T) {
	if safe(func() { prepare("function main(c){return custom(c)}", "anything") }) == nil {
		t.Fatal("custom overwritten")
	}
}
func TestSelfCheck(t *testing.T) {
	script := string(read("../templates/profile-enhancement.template.js"))
	cfg := M{"proxies": []M{{"name": "test", "type": "http", "server": "localhost", "port": 4}}, "rules": []string{"MATCH,DIRECT"}}
	if len(objs(render(script, cfg)["proxies"])) != 1 {
		t.Fatal("wrong size")
	}
	if safe(func() { render("var = ;", cfg) }) == nil {
		t.Fatal("bad script")
	}
}
func TestLifecycle(t *testing.T) {
	p := M{"type": "http", "server": "localhost", "port": 42, "name": "x"}
	k := fp(p)
	script := replace(string(read("../templates/profile-enhancement.template.js")), "PRUNED PROXIES", assignment("PRUNED_PROXIES", []M{p}))
	po := M{"nodes": []M{{"proxy": p, "fingerprint": k}}}
	pr := M{"nodes": []M{{"fingerprint": k, "pruned_at": "2020-01-01 12:00:00", "successful_maintenance_count": 3}}}
	_, pr = lifecycle(script, po, pr, nil, nil, false)
	if len(objs(po["nodes"])) != 1 || num(objs(pr["nodes"])[0]["successful_maintenance_count"]) != 3 {
		t.Fatal("untested penalized")
	}
	_, pr = lifecycle(script, po, pr, nil, nil, true)
	if len(objs(po["nodes"])) != 0 || len(objs(pr["nodes"])) != 1 {
		t.Fatal("bad expiry")
	}
}
func TestControllerRollbackGate(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/configs" {
			http.Error(w, "no", 400)
			return
		}
		io.WriteString(w, `{"version":"v1"}`)
	}))
	defer srv.Close()
	c := ctrl("tcp", strings.TrimPrefix(srv.URL, "http://"), "")
	if !c.alive() || safe(func() { c.reload("unused") }) == nil {
		t.Fatal("controller failure ignored")
	}
}
func TestRealLanes(t *testing.T) {
	k := os.Getenv("GUARD_TEST_KERNEL")
	if k == "" {
		t.Skip("supply local mihomo to exercise isolated loopback only")
	}
	var all []*candidate
	var servers []*httptest.Server
	hold := make(chan struct{})
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	for i := 0; i < 3; i++ {
		srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			h := w.(http.Hijacker)
			conn, rw, e := h.Hijack()
			if e != nil {
				return
			}
			defer conn.Close()
			rw.WriteString("HTTP/1.1 200 Connection Established\r\n\r\n")
			rw.Flush()
			select {
			case <-hold:
			case <-ctx.Done():
			}
		}))
		servers = append(servers, srv)
		host, port, _ := net.SplitHostPort(srv.Listener.Addr().String())
		n := fmt.Sprintf("test%d", i)
		all = append(all, &candidate{Name: n, Proxy: M{"type": "http", "name": n, "server": host, "port": num(port)}})
	}
	defer func() {
		close(hold)
		for _, s := range servers {
			s.Close()
		}
	}()
	p := startProbe(ctx, all, t.TempDir(), k)
	defer p.stop()
	for i, n := range all {
		p.c.set(lane(i), n.Name)
	}
	var wg sync.WaitGroup
	for i := 0; i < 3; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			conn, e := net.DialTimeout("tcp", fmt.Sprintf("127.0.0.1:%d", p.ports[i]), 2*time.Second)
			if e != nil {
				return
			}
			defer conn.Close()
			conn.SetDeadline(time.Now().Add(8 * time.Second))
			fmt.Fprint(conn, "CONNECT www.cloudflare.com:443 HTTP/1.1\r\nHost: www.cloudflare.com:443\r\n\r\n")
			var b [1024]byte
			conn.Read(b[:])
			fmt.Fprint(conn, "fixture")
			<-ctx.Done()
		}(i)
	}
	defer func() { cancel(); wg.Wait() }()
	end := time.Now().Add(5 * time.Second)
	for time.Now().Before(end) {
		m, e := p.c.api("GET", "/connections", nil)
		if e != nil {
			t.Fatal(e)
		}
		seen := map[int]bool{}
		for _, x := range objs(m["connections"]) {
			ch := strs(x["chains"])
			for i, n := range all {
				if has(ch, n.Name) && has(ch, lane(i)) {
					seen[i] = true
				}
			}
		}
		if len(seen) == 3 {
			return
		}
		time.Sleep(30 * time.Millisecond)
	}
	t.Fatal("missing independent chains")
}

// Opt-in diagnostic: only switches the private probe's selectors, never the live ones.
func TestLiveProbeSample(t *testing.T) {
	if os.Getenv("GUARD_TEST_LIVE_SAMPLE") != "1" {
		t.Skip("explicit local diagnostic only")
	}
	a := active()
	all := candidates(yamlMap(a.sub), loadPool())
	sample := []*candidate{}
	best := map[string]*candidate{}
	for _, n := range all {
		if n.Current {
			if len(sample) < 3 {
				sample = append(sample, n)
			}
			continue
		}
		d := num(n.Entry["delay_ms"])
		if d > 0 && (best[n.Prior] == nil || d < num(best[n.Prior].Entry["delay_ms"])) {
			best[n.Prior] = n
		}
	}
	for _, k := range keys(best) {
		if len(sample) < 9 {
			sample = append(sample, best[k])
		}
	}
	if len(sample) == 0 {
		t.Fatal("empty sample")
	}
	orig := st
	st = t.TempDir()
	defer func() { st = orig }()
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	defer cancel()
	p := startProbe(ctx, sample, t.TempDir(), kernel())
	defer p.stop()
	p.batch(ctx, sample)
	for _, n := range sample {
		t.Logf("current=%t prior=%s loc=%s qualified=%t delay_ms=%d reason=%s", n.Current, n.Prior, n.Loc, n.Qualified, n.Delay, n.Reason)
	}
}
func TestLock(t *testing.T) {
	d := t.TempDir()
	p := filepath.Join(d, "lock")
	defer lock(p)()
	if !errors.Is(safe(func() { defer lock(p)() }), errDeferred) {
		t.Fatal("duplicate lock")
	}
}
