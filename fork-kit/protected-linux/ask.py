import socket, sys
s = socket.socket(socket.AF_UNIX); s.connect("/run/t3code-protect.sock"); s.sendall(sys.argv[1].encode() + b"\n"); print(s.makefile().read())
