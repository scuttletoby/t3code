"""Runs the real program with its steps in sight, so the lab can end or hold it at each one. usage: python3 -I drive.py PROGRAM ACTION..."""
import importlib.util, json, os, signal, sys, time
path = sys.argv[1]
spec = importlib.util.spec_from_file_location("program", path)
program = importlib.util.module_from_spec(spec); spec.loader.exec_module(program)
cut, hold = os.environ.get("LAB_CUT"), os.environ.get("LAB_HOLD")


def step(name):
    if name == cut:
        os.kill(os.getpid(), signal.SIGKILL)
    if name == hold:
        open("/run/lab-held", "w").close(); time.sleep(600)


program.step = step
sys.argv = [path] + sys.argv[2:]
if sys.argv[1] == "account":  # the second account alone, as anybody would make it: no closed folder, no unit
    program.save_record = lambda record: None
    program.make_account({"uid": -1, "earlier": [], "personId": -2}); print(json.dumps({"done": True}))
elif sys.argv[1] == "look":  # only looking: what the check says before anything is mended
    try:
        print(json.dumps(program.check()))
    except (program.Refuse, program.Impossible) as e:
        print(json.dumps(e.answer))
else:
    program.main()
