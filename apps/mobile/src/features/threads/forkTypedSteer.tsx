// Fork (issue 2931): the phone's words for a typed message while a turn runs.
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { AppText as Text } from "../../components/ui/AppText";
import type { ComposerSendPresentation } from "./composerSendPresentation";
import type { UserMessageIntentBadgePresentation } from "./userMessageIntentBadge";

export const readBadge: UserMessageIntentBadgePresentation = {
  label: "Steer · read",
  accessibilityLabel: "The agent read this message",
};

/** Next to Send when the running turn cannot take the message: it goes in when the turn ends. */
export function ForkTurnEndNote(props: { readonly presentation: ComposerSendPresentation }) {
  const { action, alternate } = props.presentation;
  if (action === null || alternate !== null) return null;
  return <Text className="px-1 text-xs text-foreground-muted">When this turn ends</Text>;
}
