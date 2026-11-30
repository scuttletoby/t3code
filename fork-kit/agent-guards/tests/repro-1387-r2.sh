#!/bin/sh
# Every repro of the two round-2 lens comments on #1387, run against the guard: one line each, PASS or REFUSE.
cd "$(dirname "$0")" && exec python3 -B repro_1387_r2.py "$@"
