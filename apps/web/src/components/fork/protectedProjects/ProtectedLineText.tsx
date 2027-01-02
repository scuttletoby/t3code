import type { ProtectedAgents, ProtectedReasonSent } from "@t3tools/contracts";
import { type ProtectedLine, refusedWords } from "@t3tools/shared/forkProtected";
import { protectedReasonCopy, protectedWordCopy } from "@t3tools/shared/forkProtectedCopy";
import { useMessages } from "gt-react";
import { CircleHelpIcon, ShieldCheckIcon, TriangleAlertIcon } from "lucide-react";

import { Spinner } from "../../ui/spinner";
import { useProtectedReading } from "./useProtectedReading";

/** Only a line that is protected right now has the shield. */
export function ProtectedLineIcon({ line }: { readonly line: ProtectedLine }) {
  switch (line.state) {
    case "protected":
      return <ShieldCheckIcon aria-hidden className="size-4 text-success" />;
    case "testing":
      return <Spinner size="md" />;
    case "not-known":
      return <CircleHelpIcon aria-hidden className="size-4 text-muted-foreground" />;
    case "not-set-up":
    case "not-protected":
      return <TriangleAlertIcon aria-hidden className="size-4 text-warning" />;
  }
}

/** Not protected: what it is, why, and what that means for agents. */
export function RefusedText({
  reason,
  agents,
  staysClosed,
  now,
}: {
  readonly reason: ProtectedReasonSent;
  readonly agents: ProtectedAgents;
  readonly staysClosed: boolean;
  readonly now: number;
}) {
  const m = useMessages();
  const read = useProtectedReading(now);
  const { before, after } = refusedWords({ agents, staysClosed });
  return (
    <>
      <span className="font-medium text-foreground">{protectedWordCopy(before, m)}</span>{" "}
      {[
        protectedReasonCopy(reason, m, read),
        ...after.map((word) => protectedWordCopy(word, m)),
      ].join(" ")}
    </>
  );
}

/** What one machine's line says. `protectedOn`: a machine that does protect this project. */
export function ProtectedLineText({
  machine,
  line,
  protectedOn,
  now,
}: {
  readonly machine: string;
  readonly line: ProtectedLine;
  readonly protectedOn?: string | undefined;
  readonly now: number;
}) {
  const m = useMessages();
  const read = useProtectedReading(now);
  switch (line.state) {
    case "protected":
      return (
        <>
          <span className="font-medium text-foreground">
            {protectedWordCopy("protected", m, { time: read.time(line.testedAt) })}
          </span>
          {line.notes.map((note) => (
            <span key={note} className="block">
              {protectedWordCopy(`note-${note}`, m)}
            </span>
          ))}
        </>
      );
    case "testing":
      return protectedWordCopy("testing", m);
    case "not-known":
      return line.since === undefined
        ? protectedWordCopy("not-known-ever", m, { machine })
        : protectedReasonCopy(
            { key: "no-answer", blanks: { machine, time: line.since }, text: "" },
            m,
            read,
          );
    case "not-set-up":
      return (
        <>
          <span className="font-medium text-foreground">
            {protectedWordCopy("not-protected", m)}
          </span>{" "}
          {protectedOn === undefined
            ? protectedWordCopy("not-set-up", m)
            : protectedReasonCopy(
                { key: "not-set-up-here", blanks: { machine: protectedOn }, text: "" },
                m,
                read,
              )}{" "}
          {protectedWordCopy("agents-start", m)}
        </>
      );
    case "not-protected":
      return <RefusedText {...line} now={now} />;
  }
}
