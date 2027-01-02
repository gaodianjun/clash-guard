package main

import (
	"fmt"
	"github.com/Microsoft/go-winio"
	"io"
	"net/http"
	"os"
	"testing"
)

func TestWindowsNativePipeVersion(t *testing.T) {
	addr := fmt.Sprintf(`\\.\pipe\clashguard-fixture-%d`, os.Getpid())
	l, e := winio.ListenPipe(addr, nil)
	if e != nil {
		t.Fatal(e)
	}
	server := http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/version" || r.Header.Get("Authorization") != "Bearer unit" {
			w.WriteHeader(401)
			return
		}
		io.WriteString(w, `{"version":"v-test"}`)
	})}
	go server.Serve(l)
	defer server.Close()
	c := ctrl("pipe", addr, "unit")
	defer c.client.CloseIdleConnections()
	if !c.alive() {
		t.Fatal("HTTP over local named pipe failed")
	}
}
