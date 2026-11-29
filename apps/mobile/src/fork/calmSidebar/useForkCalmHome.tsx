/**
 * Fork (calm sidebar): the phone home list's calm view (rules: calmHome.logic.ts), one hook call
 * and one props spread in HomeScreen. `listProps` is `{}` while the calm view is off.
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
import {
  calmHomeLayout,
  calmHomeListProps,
  type CalmHomeGroup,
  type CalmHomeListProps,
} from "./calmHome.logic";
import { useCalmHomeSwitch } from "./calmHomeDeviceStore";
import { CALM_HOME_ENABLED_KEY, CALM_HOME_OTHER_EXPANDED_KEY } from "./calmHomeStore";
import { forkThreadRolesAtom } from "./threadRolesAtom";

type RowInfo = { readonly item: ThreadListV2ListItem };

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
  const roles = useAtomValue(forkThreadRolesAtom);
  const searching = props.searchQuery.trim().length > 0;
  return {
    listProps: <Info extends RowInfo>(
      items: ReadonlyArray<ThreadListV2ListItem>,
      renderRow: (info: Info) => ReactNode,
    ) => {
      const layout = calmHomeLayout({
        items,
        roles,
        enabled,
        searching,
        expanded,
        openThreadKey,
        now,
        scopeTitle: scope?.title ?? null,
      });
      if (layout.kind === "off") return {};
      return calmHomeListProps<Info>(layout, (info, group) => (
        <CalmRowActivation aliases={layout.aliases}>
          {group === null ? (
            renderRow(info)
          ) : (
            <View>
              {renderRow(info)}
              <CalmGroupRow group={group} onToggle={() => setExpanded(!group.expanded)} />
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
    isActive: (key) => {
      if (inner.isActive(key)) return true;
      const alias = props.aliases.get(key);
      return alias !== undefined && inner.isActive(alias);
    },
  };
  return <SwipeRowActivationContext value={activation}>{props.children}</SwipeRowActivationContext>;
}

function CalmGroupRow(props: { readonly group: CalmHomeGroup; readonly onToggle: () => void }) {
  const { group } = props;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel={group.waiting === null ? group.label : `${group.label}, ${group.waiting}`}
      accessibilityHint={group.expanded ? "Folds the other threads." : "Shows the other threads."}
      accessibilityState={{ expanded: group.expanded }}
      className="mb-1.5 mt-4 flex-row items-center gap-2.5 px-5"
      onPress={props.onToggle}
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
