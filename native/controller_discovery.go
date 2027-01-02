package main

import (
	"net"
	"regexp"
	"strings"
	"time"
)

// Only use addresses advertised by the client's own config. Never enumerate
// machine-wide pipes/ports, open a listener, or change a user's firewall.
var pipeAddress = regexp.MustCompile(`(?i)^\\\\\.\\pipe\\[a-z0-9_][a-z0-9_.-]{0,200}$`)

type endpoint struct{ kind, addr, secret string }

func windowsEndpoints(configs []M) []endpoint {
	var out []endpoint
	seen := map[endpoint]bool{}
	for _, kind := range []string{"pipe", "tcp"} {
		for _, m := range configs {
			secret := txt(m["secret"])
			a := strings.TrimSpace(txt(m["external-controller-pipe"]))
			if kind == "pipe" {
				if !pipeAddress.MatchString(a) {
					continue
				}
			} else {
				a = strings.TrimSpace(txt(m["external-controller"]))
				h, p, e := net.SplitHostPort(a)
				if e != nil || num(p) <= 0 || num(p) > 65535 {
					continue
				}
				ip := net.ParseIP(h)
				if ip != nil && ip.IsUnspecified() {
					h = "127.0.0.1"
				} else if h != "localhost" && (ip == nil || !ip.IsLoopback()) {
					continue
				}
				a = net.JoinHostPort(h, p)
			}
			ep := endpoint{kind, a, secret}
			if !seen[ep] {
				seen[ep] = true
				out = append(out, ep)
			}
		}
	}
	return out
}
func windowsController() controller {
	var ms []M
	for _, n := range []string{"clash-verge.yaml", "config.yaml"} {
		if p := join(verge, n); exists(p) {
			ms = append(ms, yamlMap(p))
		}
	}
	for _, ep := range windowsEndpoints(ms) {
		c := ctrl(ep.kind, ep.addr, ep.secret)
		c.client.Timeout = 2 * time.Second
		if c.alive() {
			c.client.Timeout = 18 * time.Second
			return c
		}
		c.client.CloseIdleConnections()
	}
	panic(errNoWindowsController)
}
