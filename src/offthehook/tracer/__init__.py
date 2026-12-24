"""Observe what a harness and everything it starts really do to files.

`launcher` starts a program under supervision, `seccomp` suspends its file accesses in the kernel,
`effects` works out what each one does, and `supervisor` asks the daemon about those that matter.
"""
