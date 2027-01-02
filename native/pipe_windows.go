package main

import (
	"context"
	"errors"
	"github.com/Microsoft/go-winio"
	"net"
)

func dialLocalPipe(ctx context.Context, addr string) (net.Conn, error) {
	if !pipeAddress.MatchString(addr) {
		return nil, errors.New("invalid local controller pipe")
	}
	return winio.DialPipeContext(ctx, addr)
}
