"""Reads tests/reservation-vectors.json (the rules of a reservation line, one source) for both test suites that run
it: tests/facts.test.py (the gate's reading, lib/heavy_facts.py) and fork-kit/gardener/tests/checks.test.py (the
gardener's reservations check over bin/t3-capacity --reservations)."""
import datetime, json, os

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'reservation-vectors.json')


def load():
    with open(PATH) as f:
        doc = json.load(f)
    if doc.get('format') != 'reservation-vectors/1':
        raise ValueError(f'{PATH}: not reservation-vectors/1')
    return doc


def now(doc):
    return datetime.datetime.fromisoformat(doc['now'])


def write_case(case, folder, at, work, gone):
    """Write one case's files into folder (a fresh reserve.d): {work} is an existing folder, {gone} one that is not
    there; each file's time is ageHours before at."""
    os.makedirs(folder, exist_ok=True)
    os.makedirs(work, exist_ok=True)
    for name, f in case['files'].items():
        path = os.path.join(folder, name)
        data = bytes.fromhex(f['hex']) if 'hex' in f else \
            f['text'].replace('{work}', work).replace('{gone}', gone).encode()
        with open(path, 'wb') as out:
            out.write(data)
        t = at.timestamp() - f['ageHours'] * 3600
        os.utime(path, (t, t))


def entry_part(got, want):
    """The keys of a listing entry that the case names (only those are compared)."""
    return {k: got.get(k) for k in want}
