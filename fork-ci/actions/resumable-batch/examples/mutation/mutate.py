"""Runs one part of the mutation example: plants each bug in a copy in memory and runs the part's checks on it."""
import json, os

import shop_checks

here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, 'shop.py'), encoding='utf-8') as f:
    source = f.read()
with open(os.path.join(here, 'mutants.json'), encoding='utf-8') as f:
    mutants = json.load(f)
with open(os.environ['BATCH_CASES'], encoding='utf-8') as f:
    asked = json.load(f)

done = {}
for case in asked:
    old, new = mutants[case]
    if source.count(old) != 1:
        done[case] = {'outcome': 'does not apply'}   # no word of batch.json's outcomes: unknown
        continue
    shop = {}
    exec(source.replace(old, new), shop)
    try:
        getattr(shop_checks, os.environ['BATCH_PART'])(shop)
        done[case] = {'outcome': 'survived', 'what': f'{old} became {new}'}
    except AssertionError:
        done[case] = {'outcome': 'killed'}
with open(os.environ['BATCH_RESULT'], 'w', encoding='utf-8') as f:
    json.dump({'cases': done}, f)
