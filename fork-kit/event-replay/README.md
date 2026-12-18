# event-replay: line up event tracks with recorded footage

Checking a recorded session (a playtest, a tutorial run, an app journey) means asking what happened when, on the
footage itself: which events fired, whether they are on the video at all, and how sure that is. `event-replay` puts
event tracks from any clock onto the footage's clock from sync marks and writes one replay page that shows it, with the
gaps and the uncertainty in plain view ([#2039](https://github.com/scuttletoby/t3code/issues/2039)).

No installer: run from a checkout of the fork. Node's standard library only, reusing the PNG reader and downscaling
of [matched-views](../matched-views/README.md); `ffprobe`/`ffmpeg` only when present, for a video. CPU only, no model
or GPU calls.

```sh
node fork-kit/event-replay/event-replay.mjs replay --frames shots/ --events run.jsonl --sync cue@frame:12 --out replay/
node fork-kit/event-replay/event-replay.mjs replay --video browser-recording-x.webm --events run.jsonl --out replay/
node fork-kit/event-replay/event-replay.mjs clip --out replay/ --event miss --window 3
```

| Command                                           | What it does                                                                                                                                         |
| ------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| `replay (--video FILE \| --frames DIR) --out DIR` | aligns the events, prints the offsets, dropped frames, events not on the footage and quiet stretches, writes `DIR/replay.html` and `DIR/replay.json` |
| `clip --out DIR (--event ID \| --at SECONDS)`     | cuts `--window` seconds (default 3) either side, clamped to the footage, from the last replay: `DIR/clips/<name>-<hash>/`                            |

Options of `replay`: `--events FILE` (repeatable); `--sync ID@frame:N` or `ID@SECONDS` (repeatable); `--frame-times
FILE` the video's frame times; `--preview-input FILE`; `--quiet N` (default 5) the seconds without events that count
as a quiet stretch; `--max-uncertainty N` (default 0.25) the largest alignment uncertainty still called strong;
`--title TEXT`.

## Inputs

**Events**, JSON lines, one event per line. Only `t` and `kind` are required:

```json
{
  "t": 5003.2,
  "clock": "server",
  "kind": "hint",
  "label": "Hint text",
  "id": "hint-1",
  "subject": "helper",
  "target": "door",
  "source": "game"
}
```

`t` is seconds on the event's `clock` (default `footage`: the same clock as the footage, no alignment needed). `id`
defaults to `<file>:<line>`, `label` to the kind, `source` (the lane) to the file name. The fork knows no event kinds:
a project's adapter writes them. A line may carry its own sync mark: `"syncFrame": N` or `"syncAt": SECONDS`.

**Footage**, one of:

- `--frames DIR` with `DIR/frames.json`: `{"frames": [{"file": "0001.png", "t": 0.0}, ...]}`, each `t` the frame's
  time in seconds. PNG frames.
- `--video FILE` (`.webm`, `.mp4`, ...). Frame times come from `--frame-times FILE` (one time in seconds per line, as
  `ffprobe -show_entries frame=best_effort_timestamp_time -of csv=p=0` prints), else from `ffprobe` if installed, else
  they are unknown and every event is marked uncertain.

**A T3 preview recording** (`browser-recording-*.webm`) is footage as it is. An input file beside it with the same
name and `.input.jsonl` (or `--preview-input FILE`) is read as one more event source on the footage clock: one line
per input, `{"t": seconds since the recording started, "input": {...}}`, the input as T3's recording compositor
receives it. Presses, clicks and key-downs become events; moves, releases, key-ups and clears are left out. T3 does not write this
file yet (see the issue).

## Alignment and what the page claims

A sync mark says "event X is first visible on frame Y" (or at a time). The event then happened between frame Y-1 and
frame Y: the estimate is the middle and half that interval is its uncertainty. Several marks on one clock are
averaged; when they disagree, the uncertainty grows to half their spread. A clock is `strong` when its uncertainty is
at most `--max-uncertainty`, else `weak`. A clock with no sync mark is not placed.

Each event gets one status:

- `on-video`: on the footage, on a strong clock, not in dropped frames.
- `uncertain`: weak alignment, at the edge of the footage, or unknown frame times.
- `dropped-frames`: inside a gap in the frame times (an interval over 1.5 times the usual one).
- `not-on-video`: before or after the footage.
- `unaligned`: its clock has no sync mark.

An event's time says when it was logged or dispatched, not that anyone saw it: the best status is "on video", never
"seen".

## The page

`replay.html` is one self-contained page for T3's HTML preview or any browser: the footage (frames embedded at most
640×400; a video up to 16 MB embedded, a bigger one copied beside the page as `footage.<ext>`), a player at real speed
by default (0.25× to 2×), event lanes per source on the footage clock, dropped frames hatched, quiet stretches shaded,
and the event list. Click or drag the timeline to seek; click a marker (or focus it and press Enter) or an event's
time in the list to select it. Selecting from the list brings the player back into view; a bar under the player names
the selected event and links back to its row. At phone width each event is a card: time and status, then the label,
then source, clock, kind and reason.

## Clips

`clip` takes the window around an event or a time, clamped at the start and end of the footage (the output says so).
A frame strip gives a frame subset (`frames/` with its own `frames.json`, usable as footage again) and `strip.png`,
eight stills side by side. A red bar between two stills marks dropped frames between them, and the band under the
stills is blue under the still nearest the selected moment; `clip.json` and the output give each still's footage time
and the gaps as text. A video needs `ffmpeg`: a stream copy (no re-encoding, so it may start up to one keyframe
early) and the same still strip. A clip is cut from the footage the replay saw: `replay.json` lists the frames with
their hashes, and a frame or video changed since then stops the clip with "run replay again".

## Reruns, stops and empty inputs

Every input is hashed (SHA-256). `replay.json`, written last, records the hash of all inputs and options and the
page's own hash: a rerun with unchanged inputs and an intact page changes nothing and says "reused"; a changed input,
or a page cut off by a stopped run, is rebuilt. Frame thumbnails are kept by content hash in `DIR/thumbs`. A clip is
built in a `.partial-<pid>` folder and renamed when done: a rerun reuses a finished clip, and leftovers of a stopped
clip are removed, never read; the build folder of a run of the same clip that is still going is left alone, and
when two runs finish the same clip, the second takes the first one's. A big video's `footage.<ext>` copy is part of
the page: if it is gone or changed, the page is rebuilt. An empty events file gives a page that says "No events" with the whole footage quiet.

Exit codes: 0 done (events off the footage are results, not errors), 2 bad arguments or input files.
