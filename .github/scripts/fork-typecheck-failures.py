#!/usr/bin/env python3
"""After a failed `vpr typecheck`: names the failed tasks and reruns each one that failed on its own (#1149).

vp stops the other tasks at the first failure (they end with exit code 137) and can drop the end of the failed
task's output, so a run can fail with no error in its log. This reads `vp run --last-details` (so it must run before
any other `vp run`), prints each failed task with its exit code, and reruns each task that was not stopped by a
signal, alone and uncached, so its whole output reaches the log. It always exits 0: the typecheck's own status
decides the job. Usage: python3 -I <this>."""
import re, subprocess, sys

ANSI = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
FAILED = re.compile(r'^\s*\[\d+\]\s+(\S+#\S+?):\s.*✗(?:.*?exit code:\s*(\d+))?')


def failed_tasks(summary):
    """[(task, exit code or None)] for each task the summary marks failed."""
    tasks = []
    for line in ANSI.sub('', summary).splitlines():
        m = FAILED.match(line)
        if m:
            tasks.append((m.group(1), int(m.group(2)) if m.group(2) else None))
    return tasks


def report(summary, rerun, out):
    tasks = failed_tasks(summary)
    if not tasks:
        print('Typecheck failed, and vp\'s summary names no failed task. The summary:', file=out)
        print(ANSI.sub('', summary).rstrip(), file=out)
        return
    print('Typecheck failed. Failed tasks:', file=out)
    for task, code in tasks:
        note = ' (stopped by a signal: vp stops the other tasks after the first failure; or out of memory)' \
            if code is not None and code >= 128 else ''
        print(f'  {task}: exit code {code if code is not None else "unknown"}{note}', file=out)
    for task, code in tasks:
        if code is None or code < 128:
            print(f'\n--- {task}, rerun alone so its whole output shows:', file=out, flush=True)
            rerun(task)


def main():
    summary = subprocess.run(['vp', 'run', '--last-details'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, errors='replace').stdout
    report(summary, lambda task: subprocess.call(['vp', 'run', '--no-cache', task]), sys.stdout)
    return 0


if __name__ == '__main__':
    sys.exit(main())
