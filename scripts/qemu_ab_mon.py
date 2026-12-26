#!/usr/bin/env python3
"""qemu_ab_mon.py <mon.sock> <out.ppm> — one HMP screendump over the qemu monitor socket."""
import socket, sys, time

s = socket.socket(socket.AF_UNIX)
s.connect(sys.argv[1])
time.sleep(0.3)
s.recv(4096)
s.sendall(("screendump %s\n" % sys.argv[2]).encode())
time.sleep(1.0)
