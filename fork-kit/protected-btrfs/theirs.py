import importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("program", "/root/program.raw.py"); p = importlib.util.module_from_spec(spec); spec.loader.exec_module(p)
path = sys.argv[1]
with p.Chain(path) as chain: print(json.dumps(p.number_of(path, chain.fd, p.mounts())))
