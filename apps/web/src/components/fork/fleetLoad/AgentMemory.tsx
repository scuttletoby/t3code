import { useAtomValue } from "@effect/atom-react";
import { use, useSyncExternalStore } from "react";
import { HiddenThreadContext } from "../../chat/backgroundThread";
import { ThreadDetailsControl } from "../../chat/ThreadDetailsControl";
import { ThreadDetailsSection } from "../../chat/ThreadDetailsSection";
import { Popover, PopoverPopup, PopoverTrigger } from "../../ui/popover";
import { agentMemoryAtom } from "./agentMemoryState";
import { AGENT_MEMORY_LABEL } from "./fleetLoad.logic";

function subscribe(onChange: () => void) {
  document.addEventListener("visibilitychange", onChange);
  return () => document.removeEventListener("visibilitychange", onChange);
}
const visible = () => document.visibilityState !== "hidden";

export function AgentMemory() {
  const hidden = use(HiddenThreadContext);
  const showing = useSyncExternalStore(subscribe, visible, () => false);
  return showing && !hidden ? <AgentMemoryRow /> : null;
}

const status = { offline: "Offline", waiting: "Waiting…", noAnswer: "No reading" };
const gb = (bytes: number) => {
  const value = bytes / 1024 ** 3;
  return value > 0 && value < 0.1 ? "<0.1" : String(Math.round(value * 10) / 10);
};
const usage = (taken: number, whole: number) => `${gb(taken)} / ${gb(whole)} GB`;

function AgentMemoryRow() {
  const { rows, taken, whole, counted } = useAtomValue(agentMemoryAtom);
  const value = counted ? usage(taken, whole) : "No reading";
  const fill = whole > 0 ? (100 * taken) / whole : 0;
  return (
    <ThreadDetailsSection
      headingId="thread-agent-memory"
      title={AGENT_MEMORY_LABEL}
      showHeading={false}
      data-thread-details-compact-rows
    >
      <div>
        <Popover>
          <PopoverTrigger
            openOnHover
            render={<ThreadDetailsControl multiline={counted < rows.length} />}
          >
            <span className="grid w-full grid-cols-[auto_minmax(1.5rem,1fr)_auto] items-center gap-x-2 text-xs font-normal">
              <span className="text-muted-foreground">{AGENT_MEMORY_LABEL}</span>
              <span
                role="meter"
                aria-label={AGENT_MEMORY_LABEL}
                aria-valuenow={fill}
                aria-valuetext={value}
                className="relative h-[3px] rounded-full bg-muted-foreground/30 dark:bg-muted-foreground/20"
              >
                {fill > 0 && (
                  <span
                    className="absolute inset-y-0 left-0 rounded-full bg-foreground/80"
                    style={{ width: `max(${fill}%, 3px)` }}
                  />
                )}
              </span>
              <span className="font-medium tabular-nums text-foreground/80">{value}</span>
              {counted < rows.length && (
                <span className="col-span-3 text-end text-2xs text-muted-foreground">
                  {counted} of {rows.length} machines
                </span>
              )}
            </span>
          </PopoverTrigger>
          <PopoverPopup side="left" sideOffset={16} width="sm" padding="compact">
            <div className="grid gap-1 text-xs">
              {rows.map((row) => (
                <div key={row.id} className="flex items-baseline justify-between gap-3">
                  <span className="min-w-0 wrap-anywhere">{row.label}</span>
                  <span className="shrink-0 tabular-nums">
                    {row.status === "sample" ? usage(row.taken, row.whole) : status[row.status]}
                  </span>
                </div>
              ))}
            </div>
          </PopoverPopup>
        </Popover>
      </div>
    </ThreadDetailsSection>
  );
}
