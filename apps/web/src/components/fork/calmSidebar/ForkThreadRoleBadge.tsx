/**
 * Fork (calm sidebar): the role badge in the thread header, "Assistant", "Orchestrator" or
 * "Sub-orchestrator", for a thread that holds a role now (the same rule as the sidebar's role
 * rows). Shown whether the calm view is on or off: the role is the server's, the view only this
 * device's. The Assistant badge uses a neutral pill with the animated mascot instead of blue.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { threadRuntimeIsActive } from "@t3tools/client-runtime/state/models";
import { threadRole } from "@t3tools/client-runtime/state/thread-roles";
import type { ScopedThreadRef } from "@t3tools/contracts";
import { useAtomValue } from "@effect/atom-react";

import { useThreadShell } from "../../../state/entities";
import { Badge } from "../../ui/badge";
import { Tooltip, TooltipPopup, TooltipTrigger } from "../../ui/tooltip";
import { AssistantMascot, useMascotMood } from "../assistantLook/AssistantMascot";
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

export function ForkThreadRoleBadge(props: { readonly threadRef: ScopedThreadRef }) {
  const thread = useThreadShell(props.threadRef);
  const roles = useAtomValue(forkThreadRolesAtom);
  const role =
    thread === null ? null : threadRole(thread, roles.get(props.threadRef.environmentId));
  const assistantWorking =
    thread !== null && role === "assistant" && threadRuntimeIsActive(thread.runtime);
  const assistantMood = useMascotMood(assistantWorking);

  if (role === null || role === "child" || role === "plain") return null;
  if (role === "assistant") {
    return (
      <Tooltip>
        <TooltipTrigger
          render={<Badge variant="outline" size="sm" data-testid="fork-thread-role-badge" />}
        >
          <span className="inline-flex items-center gap-1.5">
            <AssistantMascot mood={assistantMood} className="size-4 shrink-0" />
            <span>{TEXT.assistant.label}</span>
          </span>
        </TooltipTrigger>
        <TooltipPopup side="top">{TEXT.assistant.hint}</TooltipPopup>
      </Tooltip>
    );
  }
  return (
    <Tooltip>
      <TooltipTrigger
        render={<Badge variant="info" size="sm" data-testid="fork-thread-role-badge" />}
      >
        {TEXT[role].label}
      </TooltipTrigger>
      <TooltipPopup side="top">{TEXT[role].hint}</TooltipPopup>
    </Tooltip>
  );
}
