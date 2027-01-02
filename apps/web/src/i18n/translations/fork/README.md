# The fork's own texts

Fork only. Upstream's language files one folder up stay upstream's, byte for byte, so its imports
never meet a fork line there. Each feature the fork adds has a folder here, one file per language:
`<area>/<language>.json`. `apps/mobile/src/i18n/translations/fork` is the same, for both mobile
clients. Desktop has no fork text yet and still uses only upstream's files.

- **Add or change a text:** change the source, then run `vp run i18n:generate` in `apps/web` and in
  `apps/mobile`. New texts go, in English, to the area named after the branch. To name it yourself, run
  `node ../../scripts/fork-i18n.ts generate --area <name>` there instead. Translate them in the area.
  Texts no longer in the source leave.
- **Check:** `vp run i18n:check`. Red: a text or a language is missing, a file is empty or broken, or
  a text is no longer in the source.
- **The same text in two areas** is a note, not an error: two pull requests may each add it. The last
  area by name is shown, and the next `i18n:generate` keeps only that one.
- **A text upstream adds too** is also a note: upstream's is shown, and the next `i18n:generate`
  removes the fork's.
- **A pull request from before these folders:** merge `main`, leave the conflicts in the language files
  and `docs/fork/seams`, and run `node scripts/fork-i18n.ts move`. It moves the branch's texts here and
  takes main's copy of the rest. Running it again changes nothing.
- **A new language from upstream:** run `vp run i18n:generate` in both apps and translate.

`<language>.ts` (web only) puts one language's files in one chunk; the generator writes it.
