"""Runs one part of the review example: holds each sentence to rubric.json. A real batch would ask a reviewer here."""
import json, os

here = os.path.dirname(os.path.abspath(__file__))


def read(path):
    with open(path, encoding='utf-8') as f:
        return json.load(f)


rubric = read(os.path.join(here, 'rubric.json'))
sentences = read(os.path.join(here, f'sentences-{os.environ["BATCH_PART"]}.json'))
done = {}
for case in read(os.environ['BATCH_CASES']):
    words = sentences[case].lower().strip('.').replace(',', '').split()
    why = [f'{len(words)} words'] if len(words) > rubric['max_words'] else []
    why += [f'too hard: {w}' for w in words if w in rubric['too_hard']]
    done[case] = {'outcome': 'flagged', 'why': '; '.join(why)} if why else {'outcome': 'accepted'}
with open(os.environ['BATCH_RESULT'], 'w', encoding='utf-8') as f:
    json.dump({'cases': done}, f)
