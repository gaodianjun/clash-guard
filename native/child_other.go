//go:build !windows

package main

import "os/exec"

func quietChild(c *exec.Cmd) *exec.Cmd { return c }
