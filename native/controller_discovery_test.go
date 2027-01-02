package main

import "testing"

func TestWindowsEndpointOrderAndScope(t *testing.T) {
	ms := []M{{"external-controller-pipe": `\\.\pipe\verge-mihomo`, "external-controller": "127.0.0.1:9000", "secret": "unit"}, {"external-controller-pipe": `\\host\pipe\test`, "external-controller": "remote.invalid:9000"}, {"external-controller-pipe": `\\.\pipe\..\test`}, {"external-controller": "[::]:9100"}}
	ep := windowsEndpoints(ms)
	if len(ep) != 3 || ep[0].kind != "pipe" || ep[0].secret != "unit" || ep[1].addr != "127.0.0.1:9000" || ep[2].addr != "127.0.0.1:9100" {
		t.Fatal("unexpected endpoint order or scope")
	}
}
