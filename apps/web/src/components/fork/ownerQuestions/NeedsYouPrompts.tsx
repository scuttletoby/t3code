/**
 * Fork (issue 808): the "Waiting on you" page's open prompts of every thread (the prompt index):
 * each with the thread that shows it, or none when its chain broke past every fallback, and an
 * answer here when this app can reach the machine that asked. Read from this app's own server,
 * which reads its linked machines; nothing is kept but the last read.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: this page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type { PromptIndex } from "@t3tools/contracts/settings";
import { useNavigate } from "@tanstack/react-router";
import { KeyRoundIcon, ShieldQuestionIcon, WifiOffIcon } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "~/components/ui/button";
import { readPrimaryEnvironmentId, useConnectedEnvironmentIds } from "~/state/environments";
import { buildThreadRouteParams } from "~/threadRoutes";

import { PromptMirrorAnswer } from "../promptMirror/PromptMirrorAnswer";
import { answerHere } from "../promptMirror/promptMirrorAnswer.logic";
import { readPromptIndex } from "../promptMirror/promptMirrorApi";
import { promptIndexShownWhere, promptMirrorEntryTitle } from "../promptMirror/promptMirrorItems";
import { NEEDS_YOU_ROW, NEEDS_YOU_ROW_TEXT } from "./needsYouRow";

/** How often the rows are read again while the page is open. */
const PROMPT_INDEX_POLL_MS = 15_000;

type Row = PromptIndex["entries"][number];
const NO_ROWS: ReadonlyArray<Row> = [];

/** The open prompts, read now and again while the page is open; a failed read shows none. */
export function usePromptIndexRows(): ReadonlyArray<Row> {
  const [rows, setRows] = useState<ReadonlyArray<Row>>(NO_ROWS);
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- polls this app's server for the open prompts while the page is open
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const readOnce = async () => {
      const read = await readPromptIndex({ signal: controller.signal });
      if (controller.signal.aborted) return;
      setRows(read.type === "read" ? read.index.entries : NO_ROWS);
      timer = setTimeout(() => void readOnce(), PROMPT_INDEX_POLL_MS);
    };
    void readOnce();
    return () => {
      controller.abort();
      if (timer !== undefined) clearTimeout(timer);
    };
  }, []);
  return rows;
}

export function NeedsYouPrompts({ rows }: { readonly rows: ReadonlyArray<Row> }) {
  const navigate = useNavigate();
  const connected = useConnectedEnvironmentIds();
  const primary = readPrimaryEnvironmentId();
  // This machine's steps have their own list with its Done (NeedsYouSteps); a linked one's show here.
  const shown = rows.filter((row) => !(row.entry.kind === "step" && row.entry.machine === null));
  if (shown.length === 0 || primary === null) return null;
  return (
    <section aria-label="Prompts waiting in threads" className="flex flex-col gap-1">
      <h2 className="px-3 text-xs font-medium text-muted-foreground">Prompts waiting in threads</h2>
      {shown.map((row) => {
        const { entry, reading } = row;
        const answer = answerHere(
          entry,
          { environmentId: primary, threadId: entry.childThreadId },
          connected,
        );
        const secret = entry.kind === "secret" || entry.kind === "pairing";
        const Icon =
          entry.status === "offline" ? WifiOffIcon : secret ? KeyRoundIcon : ShieldQuestionIcon;
        return (
          <div
            key={`${entry.machine?.environmentId ?? ""}\u0000${entry.childThreadId}\u0000${entry.promptId ?? ""}`}
            className={NEEDS_YOU_ROW}
          >
            <Icon className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
            <div className={`${NEEDS_YOU_ROW_TEXT} gap-1`}>
              <p className="text-sm">{promptMirrorEntryTitle(entry)}</p>
              {entry.why ? <p className="text-xs text-muted-foreground">{entry.why}</p> : null}
              <p className="text-xs text-muted-foreground">{promptIndexShownWhere(row)}</p>
              {answer === null ? null : <PromptMirrorAnswer answer={answer} />}
            </div>
            {reading === null || reading.title === null ? null : (
              <Button
                size="sm"
                variant="outline"
                onClick={() =>
                  void navigate({
                    to: "/$environmentId/$threadId",
                    params: buildThreadRouteParams({
                      environmentId: reading.environmentId,
                      threadId: reading.threadId,
                    }),
                  })
                }
              >
                Open thread
              </Button>
            )}
          </div>
        );
      })}
    </section>
  );
}
