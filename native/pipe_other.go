//go:build !windows

package main

import (
	"context"
	"errors"
	"net"
)

func dialLocalPipe(context.Context, string) (net.Conn, error) {
	return nil, errors.New("Windows named pipes unavailable on this platform")
}
