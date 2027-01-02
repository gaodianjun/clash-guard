package main

import (
	"golang.org/x/sys/windows"
	"os/exec"
	"syscall"
)

// The scheduled core is a GUI-subsystem binary. Its console children must
// not allocate a console either. Pipes, exit status and cancellation still work.
func quietChild(c *exec.Cmd) *exec.Cmd {
	if c.SysProcAttr == nil {
		c.SysProcAttr = &syscall.SysProcAttr{}
	}
	c.SysProcAttr.CreationFlags |= windows.CREATE_NO_WINDOW
	return c
}
