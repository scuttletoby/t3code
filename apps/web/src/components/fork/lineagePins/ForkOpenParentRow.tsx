/**
 * Fork (issue 3307): the way back above the message box of a thread that works for another one: a
 * sub-orchestrator, a gardener or an agent started through T3. A provider's own subagent has the
 * same button in the bar that stands in for its message box (ProviderSubagentBar). It sits outside
 * the composer, whose banners make way for a waiting question.
 */
import { T } from "gt-react";
import { ArrowUpLeftIcon, BotIcon } from "lucide-react";

import { ComposerBanner } from "../../chat/ComposerBanner";
import type { MessagesTimeline } from "../../chat/MessagesTimeline";
import { Button } from "../../ui/button";
import { Tooltip, TooltipPopup, TooltipTrigger } from "../../ui/tooltip";
import type { ForkOrchestratorLink } from "./useForkOrchestratorLink";

type ParentThreadLink = NonNullable<Parameters<typeof MessagesTimeline>[0]["parentThreadLink"]>;

export function ForkOpenParentRow(props: {
  readonly lead: ForkOrchestratorLink;
  /** Upstream's own link; null or false where there is none or another bar shows its button. */
  readonly link: ParentThreadLink | null | false;
}) {
  const { lead, link: own } = props;
  // A side chat is the person's own talk, and a workflow step leads to its run, not to a parent.
  const ownParent = own && !own.sideChat && own.relation === undefined ? own : null;
  const link: ParentThreadLink | null =
    "parentThreadLink" in lead.row ? lead.row.parentThreadLink : ownParent;
  if (link?.open === undefined) return null;
  return (
    <ComposerBanner.Root detached density="comfortable" className="mb-2" data-fork-open-parent>
      <ComposerBanner.Row>
        <ComposerBanner.Icon>
          <BotIcon />
        </ComposerBanner.Icon>
        <ComposerBanner.Content>
          <Tooltip>
            <TooltipTrigger render={<span className="min-w-0 truncate font-medium" />}>
              {link.title}
            </TooltipTrigger>
            <TooltipPopup side="top">{link.title}</TooltipPopup>
          </Tooltip>
        </ComposerBanner.Content>
        <ComposerBanner.Actions>
          <Button size="xs" variant="ghost" onClick={link.open}>
            <ArrowUpLeftIcon />
            <T>Open parent</T>
          </Button>
        </ComposerBanner.Actions>
      </ComposerBanner.Row>
    </ComposerBanner.Root>
  );
}
