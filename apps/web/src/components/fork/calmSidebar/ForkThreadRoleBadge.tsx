/**
 * Fork (calm sidebar): the header's badge for a thread that holds a role now, calm view on or off.
 * Below `sm` it is its icon alone, or the title has no room; its end margin keeps it off the
 * header's buttons, which are wider there than the room the header leaves for them.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { threadRuntimeIsActive } from "@t3tools/client-runtime/state/models";
import { threadRole } from "@t3tools/client-runtime/state/thread-roles";
import type { ScopedThreadRef } from "@t3tools/contracts/environment";
import { useAtomValue } from "@effect/atom-react";
import { NetworkIcon, SproutIcon } from "lucide-react";

import { useThreadShell } from "../../../state/entities";
import { Badge } from "../../ui/badge";
import { Tooltip, TooltipPopup, TooltipTrigger } from "../../ui/tooltip";
import { AssistantFaceIcon } from "../assistantLook/AssistantFaceIcon";
import { forkThreadRolesAtom } from "./threadRolesAtom";

const TEXT = {
  assistant: {
    label: "Assistant",
    hint: "This thread is the assistant (threadRoles in the settings).",
  },
  orchestrator: {
    label: "Orchestrator",
    hint: "This thread is its project's orchestrator (threadRoles in the settings).",
  },
  subOrchestrator: {
    label: "Sub-orchestrator",
    hint: "This thread works under its project's orchestrator (threadRoles in the settings); the orchestrator's side panel lists it.",
  },
  gardener: {
    label: "Gardener",
    hint: "This thread is its project's gardener (threadRoles in the settings).",
  },
} as const;

const ICON = {
  orchestrator: NetworkIcon,
  subOrchestrator: NetworkIcon,
  gardener: SproutIcon,
} as const;

export function ForkThreadRoleBadge(props: { readonly threadRef: ScopedThreadRef }) {
  const thread = useThreadShell(props.threadRef);
  const roles = useAtomValue(forkThreadRolesAtom);
  const role =
    thread === null ? null : threadRole(thread, roles.get(props.threadRef.environmentId));
  const assistantWorking =
    thread !== null && role === "assistant" && threadRuntimeIsActive(thread.runtime);

  if (role === null || role === "child" || role === "plain") return null;
  if (role === "assistant") {
    return (
      <Tooltip>
        <TooltipTrigger
          render={
            <Badge
              variant="outline"
              size="sm"
              className="max-sm:me-2.5"
              data-testid="fork-thread-role-badge"
            />
          }
        >
          <span className="inline-flex items-center gap-1.5">
            <AssistantFaceIcon mood={assistantWorking ? "working" : "quiet"} />
            <span className="max-sm:sr-only">{TEXT.assistant.label}</span>
          </span>
        </TooltipTrigger>
        <TooltipPopup side="top">{TEXT.assistant.hint}</TooltipPopup>
      </Tooltip>
    );
  }
  const Icon = ICON[role];
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Badge
            variant="info"
            size="sm"
            className="max-sm:me-2.5"
            data-testid="fork-thread-role-badge"
          />
        }
      >
        <Icon className="sm:hidden" aria-hidden />
        <span className="max-sm:sr-only">{TEXT[role].label}</span>
      </TooltipTrigger>
      <TooltipPopup side="top">{TEXT[role].hint}</TooltipPopup>
    </Tooltip>
  );
}
