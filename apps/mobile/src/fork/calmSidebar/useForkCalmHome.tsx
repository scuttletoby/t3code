/**
 * Fork (calm sidebar): the phone home list's calm view (rules: calmHome.logic.ts), one hook call
 * and one props spread in HomeScreen. `listProps` is `{}` while the calm view is off. While this
 * device's assistant chat view switch is on, the assistant's role row is drawn as a card.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own text is English only; upstream's translation catalogs hold no fork keys. */
import { useAtomValue } from "@effect/atom-react";
import { use, type ReactNode } from "react";
import { Pressable, View } from "react-native";

import { SymbolView } from "../../components/ui/AppSymbol";
import { AppText as Text } from "../../components/ui/AppText";
import {
  type SwipeRowActivation,
  SwipeRowActivationContext,
} from "../../features/home/swipe-row-activation";
import type { ThreadListV2ListItem } from "../../features/threads/threadListV2";
import { useAssistantChatView } from "../assistantLook/assistantLookDeviceStore";
import { AssistantCard } from "./AssistantCard";
import {
  calmGroupWakeKeys,
  calmHomeLayout,
  calmHomeListProps,
  calmRolesAtom,
  calmRowIsActive,
  type CalmHomeGroup,
  type CalmHomeListItem,
  type CalmHomeListProps,
} from "./calmHome.logic";
import { useCalmHomeSwitch } from "./calmHomeDeviceStore";
import { CALM_HOME_ENABLED_KEY, CALM_HOME_OTHER_EXPANDED_KEY } from "./calmHomeStore";
import { forkThreadRolesAtom } from "./threadRolesAtom";

type RowInfo = { readonly item: CalmHomeListItem };

export interface ForkCalmHome {
  readonly listProps: <Info extends RowInfo>(
    items: ReadonlyArray<ThreadListV2ListItem>,
    renderRow: (info: Info) => ReactNode,
  ) => CalmHomeListProps<Info>;
}

export function useForkCalmHome(
  props: { readonly searchQuery: string },
  scope: { readonly title: string } | null,
  openThreadKey: string | null,
  now: string,
): ForkCalmHome {
  const [enabled] = useCalmHomeSwitch(CALM_HOME_ENABLED_KEY);
  const [expanded, setExpanded] = useCalmHomeSwitch(CALM_HOME_OTHER_EXPANDED_KEY);
  const [assistantCard] = useAssistantChatView();
  const roles = useAtomValue(calmRolesAtom(enabled, forkThreadRolesAtom));
  const searching = props.searchQuery.trim().length > 0;
  return {
    listProps: <Info extends RowInfo>(
      items: ReadonlyArray<ThreadListV2ListItem>,
      renderRow: (info: Info) => ReactNode,
    ) => {
      const layoutFor = (open: boolean) =>
        calmHomeLayout({
          items,
          roles,
          enabled,
          searching,
          expanded: open,
          openThreadKey,
          now,
          scopeTitle: scope?.title ?? null,
          assistantCard,
        });
      const layout = layoutFor(expanded);
      if (layout.kind === "off") return {};
      const toggle = (activation: SwipeRowActivation | null) => {
        const next = !expanded;
        const wake =
          activation === null
            ? null
            : calmGroupWakeKeys(layout, layoutFor(next), activation.isActive);
        if (activation !== null && wake !== null) activation.activate(wake);
        setExpanded(next);
      };
      return calmHomeListProps<Info>(layout, (info, group, card) => (
        <CalmRowActivation aliases={layout.aliases}>
          {group === null && card === null ? (
            renderRow(info)
          ) : (
            <View>
              {card === null ? (
                renderRow(info)
              ) : (
                <AssistantCard card={card}>{renderRow(info)}</AssistantCard>
              )}
              {group === null ? null : <CalmGroupRow group={group} onToggle={toggle} />}
            </View>
          )}
        </CalmRowActivation>
      ));
    },
  };
}

/**
 * Upstream wakes swipe rows by their index in its own list; a calm row is also awake while the
 * upstream row at its index is, so moved rows near the viewport keep their swipe actions.
 */
function CalmRowActivation(props: {
  readonly aliases: ReadonlyMap<string, string>;
  readonly children: ReactNode;
}) {
  const inner = use(SwipeRowActivationContext);
  if (inner === null || props.aliases.size === 0) return props.children;
  const activation: SwipeRowActivation = {
    ...inner,
    isActive: (key) => calmRowIsActive(props.aliases, inner.isActive, key),
  };
  return <SwipeRowActivationContext value={activation}>{props.children}</SwipeRowActivationContext>;
}

/**
 * Upstream's list wakes nothing when only the calm rows change, so the toggle wakes them. The
 * activation here is CalmRowActivation's: its isActive already applies the aliases.
 */
function CalmGroupRow(props: {
  readonly group: CalmHomeGroup;
  readonly onToggle: (activation: SwipeRowActivation | null) => void;
}) {
  const { group } = props;
  const activation = use(SwipeRowActivationContext);
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={group.waiting === null ? group.label : `${group.label}, ${group.waiting}`}
      accessibilityHint={group.expanded ? "Folds the other threads." : "Shows the other threads."}
      accessibilityState={{ expanded: group.expanded }}
      className="mb-1.5 mt-4 flex-row items-center gap-2.5 px-5"
      onPress={() => props.onToggle(activation)}
      style={({ pressed }) => ({ opacity: pressed ? 0.6 : 1 })}
    >
      <Text className="text-xs font-t3-medium text-foreground-tertiary">{group.label}</Text>
      {group.waiting === null ? null : (
        <Text className="text-xs font-t3-medium text-foreground-secondary">{group.waiting}</Text>
      )}
      <View className="h-px flex-1 bg-border" />
      <SymbolView
        name="chevron.down"
        size={10}
        tintColorClassName="accent-foreground-muted"
        type="monochrome"
        style={{ transform: [{ rotate: group.expanded ? "180deg" : "0deg" }] }}
      />
    </Pressable>
  );
}
