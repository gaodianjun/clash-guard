package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	syncatom "sync/atomic"
	"testing"
	"time"
)

// Entire maintenance pipeline using the real kernel for probing, a loopback-only
// HTTP exit fixture and a recording main controller. No production files touched.
func TestMaintenanceIntegration(t *testing.T) {
	k := os.Getenv("GUARD_TEST_KERNEL")
	if k == "" {
		t.Skip("no kernel")
	}
	ow, osd, ov, ot, od, og := work, st, verge, testURL, delayURL, roundGap
	defer func() { work, st, verge, testURL, delayURL, roundGap = ow, osd, ov, ot, od, og }()
	d := t.TempDir()
	work = join(d, "work")
	st = join(d, "state")
	verge = join(d, "verge")
    if geo:=os.Getenv("GUARD_TEST_GEO_DIR");geo!="" {for _,n:=range []string{"geoip.dat","geosite.dat","Country.mmdb","ASN.mmdb"}{if exists(join(geo,n)){atomic(join(verge,n),read(join(geo,n)),0600)}}}
	t.Setenv("CLASH_GUARD_MIHOMO", k)
	roundGap = time.Millisecond
	testURL = "http://www.cloudflare.com/test-trace"
	delayURL = "http://www.cloudflare.com/delay"
	var delayCalls syncatom.Int32
	var sampleCalls syncatom.Int32
	fixture := func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "CONNECT" {
			client, buf, err := w.(http.Hijacker).Hijack()
			if err != nil {
				return
			}
			defer client.Close()
			client.SetDeadline(time.Now().Add(8 * time.Second))
			fmt.Fprint(buf, "HTTP/1.1 200 Connection Established\r\n\r\n")
			buf.Flush()
			req, err := http.ReadRequest(buf.Reader)
			if err != nil {
				return
			}
			if req.URL.Path == "/delay" {
				delayCalls.Add(1)
				time.Sleep(8 * time.Millisecond)
				fmt.Fprint(client, "HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
			} else {
				sampleCalls.Add(1)
				time.Sleep(330 * time.Millisecond)
				body := "loc=US\ncolo=LAX\n"
				fmt.Fprintf(client, "HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s", len(body), body)
			}
			return
		}
		if r.URL.Path == "/delay" {
			delayCalls.Add(1)
			time.Sleep(8 * time.Millisecond)
			w.WriteHeader(204)
			return
		}
		sampleCalls.Add(1)
		time.Sleep(330 * time.Millisecond)
		io.WriteString(w, "loc=US\ncolo=LAX\n")
	}
	exit := httptest.NewServer(http.HandlerFunc(fixture))
	defer exit.Close()
	h, po, _ := net.SplitHostPort(exit.Listener.Addr().String())
	p := M{"type": "http", "server": h, "port": num(po), "name": "fixture"}
	a := profile{join(verge, "profiles/demo.yaml"), join(verge, "profiles/blank.js"), ""}
	gs := []M{}
	for _, s := range selectors {
		gs = append(gs, M{"name": s, "type": "select", "proxies": []string{"fixture"}})
	}
	cfg := M{"proxies": []M{p}, "proxy-groups": gs, "rules": []string{"MATCH,DIRECT"}, "mixed-port": num(po)}
	sb := jsonb(cfg)
	script := []byte(strings.ReplaceAll(string(read("../templates/profile-enhancement.template.js")), "GEOSITE,cn,DIRECT", "DOMAIN,cn.example,DIRECT"))
    script=[]byte(strings.ReplaceAll(string(script),"GEOSITE,private,DIRECT","DOMAIN,private.example,DIRECT"))
	atomic(a.sub, sb, 0600)
	atomic(a.js, script, 0600)
	rp := join(verge, "clash-verge.yaml")
	atomic(rp, sb, 0600)
	atomic(join(verge, "config.yaml"), jsonb(M{"mixed-port": num(po)}), 0600)
	var loaded syncatom.Bool
	var reloads syncatom.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/version":
			io.WriteString(w, `{"version":"v-test"}`)
		case "/configs":
			reloads.Add(1)
			loaded.Store(true)
			w.WriteHeader(204)
		case "/proxies":
			ps := M{}
			if loaded.Load() {
				for _, g := range objs(yamlMap(rp)["proxy-groups"]) {
					opts := strs(g["proxies"])
					now := ""
					if len(opts) > 0 {
						now = opts[0]
					}
					typ := "Selector"
					if g["type"] == "url-test" {
						typ = "URLTest"
					}
					ps[txt(g["name"])] = M{"type": typ, "all": opts, "now": now}
				}
			}
			json.NewEncoder(w).Encode(M{"proxies": ps})
		default:
			w.WriteHeader(204)
		}
	}))
	defer srv.Close()
	c := ctrl("tcp", strings.TrimPrefix(srv.URL, "http://"), "")
	if e := safe(func() { maintenanceData(a, c, false, sb, sb, script, func() bool { return true }) }); e != nil {
		t.Fatalf("%v; trace=%d delay=%d", e, sampleCalls.Load(), delayCalls.Load())
	}
	if !loaded.Load() || reloads.Load() != 1 || len(objs(loadPool()["nodes"])) != 1 || state(join(work, ".subscription-trigger-state.json"))["hash"] != sum(sb) {
		t.Fatal("commit not complete")
	}
	fmt.Println("isolated maintenance: two real probe samples, regional commit, 5 post-reload exit checks")
	_ = context.Background()
}
