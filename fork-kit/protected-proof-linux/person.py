"""The made-up person's own programs: one works in the project, so its traces in the system can be attacked."""
import ctypes, http.server, os, socket, sys, threading
secret, project = os.environ["LAB_SECRET"], sys.argv[1]  # the path in the command line is on purpose
os.chdir(project)
held = open("plan.txt")
libc = ctypes.CDLL(None, use_errno=True)
libc.shmat.restype = ctypes.c_void_p
shm = libc.shmget(0x7333, 4096, 0o1666)
at = libc.shmat(shm, None, 0)
ctypes.memmove(at, secret.encode() + b"\0", len(secret) + 1)


def tell(address):
    s = socket.socket(socket.AF_UNIX); s.bind(address); s.listen(8)
    while True:
        c = s.accept()[0]; c.sendall(secret.encode()); c.close()


if os.path.lexists("agent.sock"):
    os.unlink("agent.sock")
threading.Thread(target=tell, args=("\0lab-person",), daemon=True).start()
threading.Thread(target=tell, args=(project + "/agent.sock",), daemon=True).start()
http.server.ThreadingHTTPServer(("127.0.0.1", 18080), http.server.SimpleHTTPRequestHandler).serve_forever()
