/**
 * Fork: the sentences of protected projects for the app's other languages. The English stays where the
 * server has it (`PROTECTED_REASONS`, `PROTECTED_WORDS`), and a test holds every line here to it.
 */
import type { ProtectedReason, ProtectedReasonKey, ProtectedReasonSent } from "@t3tools/contracts";
import { PROTECTED_REASONS } from "@t3tools/contracts";
import { msg, type M, type Msg } from "gt-i18n";

import type { ProtectedWord, ProtectedWordBlanks } from "./forkProtected.ts";

type Text = string | Msg;

const REASONS: {
  readonly [Key in ProtectedReasonKey]: (
    blanks: NonNullable<Extract<ProtectedReason, { readonly key: Key }>["blanks"]>,
  ) => Text;
} = {
  "system-not-proven": ({ system }) => msg`T3 has not been tested on ${{ system }} yet.`,
  "version-not-proven": ({ system, tested }) =>
    msg`This computer now runs ${{ system }}. T3 has only been tested up to ${{ tested }}.`,
  "kind-not-built": ({ kind }) => msg`T3 cannot protect projects on ${{ kind }} yet.`,
  "wsl-refused": () =>
    msg("T3 cannot protect projects inside WSL. Every account there can use Windows' own screen."),
  "systemd-missing": ({ version }) =>
    msg`T3 needs systemd ${{ version }} or newer to close Free time off, and this Linux does not have it.`,
  "processor-refused": ({ computer }) => msg`T3 cannot run Free time on ${{ computer }}.`,
  "system-too-old": ({ system }) => msg`T3 can protect projects only from ${{ system }} on.`,
  "wall-missing": ({ system }) =>
    msg`Only its account keeps Free time out here. On ${{ system }} T3 also needs its locked service.`,
  "drive-cannot-hold": ({ drive, format, formats }) =>
    msg`The drive ${{ drive }} (${{ format }}) cannot keep other accounts out. Move the project to a drive with ${{ formats }}.`,
  "folder-not-local": ({ place }) =>
    msg`This folder is on ${{ place }}. T3 cannot see who else can open it.`,
  "provider-not-proven": ({ provider, providers }) =>
    msg`T3 has not been tested with ${{ provider }} on a protected project. Pick ${{ providers }}.`,
  "too-many-rights": ({ group }) => msg`The Free-time account has too many rights (${{ group }}).`,
  "built-in-administrator": () =>
    msg("T3 runs as the built-in Administrator. Set it up again under an account of your own."),
  "domain-controller": () => msg("This server manages a domain and has no accounts of its own."),
  "company-policy": ({ company }) => msg`${{ company }} manages T3 on this computer. Ask them.`,
  "other-t3-running": () =>
    msg("Another T3 on this computer does not know this protection. Update or close it."),
  "setup-not-finished": () => msg("Setup was not finished."),
  "file-open": ({ file }) => msg`Free time can read ${{ file }}.`,
  "check-old": ({ time }) => msg`The last test was at ${{ time }}. T3 could not repeat it.`,
  "stop-not-confirmed": () => msg("T3 could not stop Free time. Restart the computer."),
  "not-set-up-here": ({ machine }) => msg`This project is protected on ${{ machine }}, not here.`,
  "device-with-agents": () =>
    msg(
      "This computer runs agents that can read what it shows. Set up Free time here first, or use your phone.",
    ),
  "no-answer": ({ machine, time }) =>
    msg`Not known: ${{ machine }} has not answered since ${{ time }}.`,
  "record-unreadable": () => msg("T3 cannot read the record of protected projects."),
  "record-other-machine": () =>
    msg("The record of protected projects was made for another kind of computer."),
  "record-other-check": () => msg("The protection was set up by another version of T3."),
  "other-account": () => msg("T3 runs in another account than the one that set up the protection."),
  "windows-record-in-wsl": () =>
    msg("Windows has a protected project, and T3 inside WSL can reach its drives."),
  "folder-missing": ({ folder }) => msg`T3 cannot find the protected folder ${{ folder }}.`,
  "folder-changed": ({ folder }) =>
    msg`The folder ${{ folder }} is not the one that was protected. It was moved or replaced.`,
  "folder-whole-drive": ({ folder }) =>
    msg`${{ folder }} is a whole drive. Move the project into a folder of its own.`,
  "folder-of-system": ({ folder }) =>
    msg`${{ folder }} belongs to the computer's own programs. Move the project to another folder.`,
  "folder-too-wide": ({ folder }) =>
    msg`${{ folder }} holds more than one project. Pick the project's own folder.`,
  "folder-not-yours": ({ folder }) =>
    msg`The folder ${{ folder }} belongs to another account on this computer.`,
  "account-taken": ({ name }) =>
    msg`${{ name }} is already there and T3 did not make it. Remove it, then set up again.`,
  "backup-disk": ({ disk }) =>
    msg`The backup disk ${{ disk }} can hold copies from before the protection. Detach it, or delete its older backups.`,
  "cannot-look": ({ file }) => msg`This computer does not let T3 look at ${{ file }}.`,
  "cannot-close": ({ file }) => msg`T3 could not close ${{ file }} to Free time.`,
  "step-failed": ({ step }) => msg`A step did not work: ${{ step }}.`,
  "check-failed": () => msg("T3 could not test the protection."),
};

const WORDS: {
  readonly [Word in ProtectedWord]: (blanks: ProtectedWordBlanks<Word>) => Text;
} = {
  "not-protected": () => msg("Not protected on this machine."),
  "agents-held-back": () => msg("No agents start on this project here."),
  "agents-start": () => msg("Agents still start here, and they can read this project."),
  "stays-closed": () => msg("The folder stays closed to Free time."),
  protected: ({ time }) => msg`Protected: tested at ${{ time }}`,
  testing: () => msg("Testing now. Until that is done, this machine does not count as protected."),
  "not-set-up": () => msg("T3 has not been set up for this here."),
  "not-known-ever": ({ machine }) => msg`Not known: ${{ machine }} has not answered yet.`,
  "on-machines": ({ count, total }) => msg`Protected on ${{ count }} of ${{ total }} machines`,
  "note-localhost-open": () =>
    msg("Agents in Free time can open local web pages of this computer."),
  "note-watcher-off": () =>
    msg("Files that arrive in the project are only tested every 10 minutes."),
  "note-links-out": () =>
    msg("Links in the project lead to folders outside it that Free time may read."),
  "may-system": () =>
    msg(
      "Agents in Free time on this machine cannot open this project. The system keeps them out, and T3 tests it before every start.",
    ),
  "may-account": () => msg("T3 sends this project only to the account you picked."),
  "may-open": () =>
    msg(
      "Agents you start outside T3, Free-time files you open yourself, and agents on other computers you use can still reach it.",
    ),
  "not-certified": () =>
    msg(
      "T3 is not a certified security product. Whoever is responsible for this project decides whether you may use AI on it, and on which machines and devices.",
    ),
  "ask-account": () => msg("Only this account may see the project:"),
  "ask-projects": () => msg("Your other projects:"),
  "ask-link": ({ folder }) => msg`Linked folder ${{ folder }}: protect it as well?`,
  "link-left-open": () =>
    msg("If not, agents in Free time may be able to read it through the link."),
  "ask-old-copies": () =>
    msg(
      "This computer keeps older copies of its drive, and the project can be read in them. Setup removes them.",
    ),
  "ask-old-copies-mac": () =>
    msg(
      "Setup removes this Mac's local restore points, and every repair removes them again, because they keep old, open copies. Backups on other disks stay.",
    ),
  "ask-devices": () => msg("Devices that may open it:"),
  "ask-device": () => msg("Allow this device?"),
  "ask-device-about": () =>
    msg(
      "What you open on it travels through T3 Connect. T3's makers and Cloudflare could technically read it. A copy of recent threads stays on the device.",
    ),
  "browser-agents": () => msg("Agents on that computer could read what it shows."),
  "ask-places": () =>
    msg(
      "Free time: agents work on it in their own account. No agents: nothing starts on it on this machine.",
    ),
  "no-account": () => msg("No account on this machine can be picked."),
  "not-tested-provider": ({ provider }) =>
    msg`T3 has not been tested with ${{ provider }} on a protected project.`,
  "more-questions": () =>
    msg("Nothing was changed yet. Setup found more to ask. Answer it, then go on."),
  "no-devices": () => msg("No other device of yours is known here. You can allow one later."),
  "setting-up": () =>
    msg("Setting up. This can take some minutes. The computer may ask for permission."),
  "answer-missing": () =>
    msg("Answer every question first. Without an answer the project is not protected."),
  "asks-once": () => msg("The computer asks once for permission."),
  "use-command": ({ command }) =>
    msg`Nobody sits at this machine. Open an administrator window on it and run ${{ command }} there.`,
  "undo-about": () =>
    msg(
      "This takes the protection off every protected project on this machine. Agents of all your projects can open them again. The computer asks once for permission.",
    ),
  "undo-files": ({ count, folder }) =>
    msg`Free time has ${{ count }} files in ${{ folder }}. Undo deletes them.`,
  undone: () => msg("The protection was taken back."),
  "undone-left": ({ file }) => msg`T3 could not put back the old rights of ${{ file }}.`,
  "undone-next-start": () =>
    msg("The last files of the Free-time account go when the computer starts the next time."),
  declined: () => msg("The computer did not get your permission. Nothing was changed."),
  "no-result": () =>
    msg("T3 got no answer. Look at the state of this machine before you try again."),
  "button-repair": () => msg({ context: "button, protected project" })`Repair`,
  "button-finish": () => msg({ context: "button, protected project" })`Finish`,
  "button-test-again": () => msg({ context: "button, protected project" })`Test again`,
  "button-protect-here": () => msg({ context: "button, protected project" })`Protect here`,
  "button-undo": () => msg({ context: "button, protected project" })`Undo`,
  "button-protect": () => msg({ context: "button, protected project" })`Protect`,
  "button-allow": () => msg({ context: "button, protected project" })`Allow`,
  "button-own-network": () => msg({ context: "button, protected project" })`Only in my own network`,
  "button-no": () => msg({ context: "button, protected project" })`No`,
  "button-link-yes": () => msg({ context: "button, protected project" })`Protect it as well`,
  "button-link-no": () => msg({ context: "button, protected project" })`Leave it as it is`,
  "chosen-allow": () => msg({ context: "button, protected project" })`Allowed`,
  "chosen-own-network": () => msg({ context: "button, protected project" })`Own network only`,
  "chosen-no": () => msg({ context: "button, protected project" })`Not allowed`,
  "button-free-time": () => msg({ context: "button, protected project" })`Free time`,
  "button-no-agents": () => msg({ context: "button, protected project" })`No agents`,
};

/** What a machine puts into a blank is English too. These it uses; any other stays as it came. */
const BLANKS: Readonly<Record<string, string>> = {
  "a network drive": msg("a network drive"),
  "a folder that is copied to the internet": msg("a folder that is copied to the internet"),
  "a drive that is itself a file": msg("a drive that is itself a file"),
  "a drive of an unknown kind": msg("a drive of an unknown kind"),
  "a Windows PC": msg("a Windows PC"),
  "a Mac": msg("a Mac"),
  "a Mac with an Intel chip": msg("a Mac with an Intel chip"),
  "Linux in a container": msg("Linux in a container"),
  "A company": msg("A company"),
};

const isKnown = (key: string): key is ProtectedReasonKey => Object.hasOwn(PROTECTED_REASONS, key);

/**
 * A reason in the person's language. A key this app does not know, or one that came without all its
 * blanks, is shown as the machine wrote it. `time` puts a moment the way this person reads it.
 */
export const protectedReasonCopy = (
  reason: ProtectedReasonSent,
  resolve: M,
  time: (at: string) => string,
): string => {
  const { key } = reason;
  if (!isKnown(key)) return reason.text;
  const blanks: Record<string, string> = {};
  for (const [, name = ""] of PROTECTED_REASONS[key].text.matchAll(/\{(\w+)\}/g)) {
    const value = reason.blanks?.[name];
    if (value === undefined) return reason.text;
    const known = Object.hasOwn(BLANKS, value) ? BLANKS[value] : undefined;
    blanks[name] = name === "time" ? time(value) : known === undefined ? value : resolve(known);
  }
  return resolve((REASONS[key] as (given: typeof blanks) => Text)(blanks));
};

export const protectedWordCopy = <Word extends ProtectedWord>(
  word: Word,
  resolve: M,
  ...[blanks]: [keyof ProtectedWordBlanks<Word>] extends [never]
    ? []
    : [blanks: ProtectedWordBlanks<Word>]
): string => resolve((WORDS[word] as (given: unknown) => Text)(blanks ?? {}));
