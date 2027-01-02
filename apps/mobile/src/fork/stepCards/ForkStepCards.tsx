/**
 * Fork (issue 3377): above the composer, each step this thread's work waits on a person for: what to
 * do, which thread asks, since when, and *Mark done*. As in apps/mobile-nitro.
 */
import { useAtomRefresh, useAtomValue } from "@effect/atom-react";
import {
  createStepCardAtoms,
  type StepCard,
  stepCardFrom,
  stepCardLabels,
} from "@t3tools/client-runtime/fork/step-cards";
import { AuthOrchestrationOperateScope, type ScopedThreadRef } from "@t3tools/contracts";
import { useMessages } from "gt-react-native";
import { useState } from "react";
import { Pressable, View } from "react-native";

import { AppText as Text } from "../../components/ui/AppText";
import { connectionAtomRuntime } from "../../connection/runtime";
import { copyTextWithHaptic } from "../../lib/copyTextWithHaptic";
import { tryOpenExternalUrl } from "../../lib/openExternalUrl";
import { useEnvironmentScope } from "../../state/session";
import { useAtomCommand } from "../../state/use-atom-command";

const atoms = createStepCardAtoms(connectionAtomRuntime);

export function ForkStepCards({ threadRef }: { readonly threadRef: ScopedThreadRef | null }) {
  return threadRef === null ? null : <Cards threadRef={threadRef} />;
}

function Cards({ threadRef }: { readonly threadRef: ScopedThreadRef }) {
  const cards = useAtomValue(atoms.cardsAtom(threadRef));
  const refresh = useAtomRefresh(atoms.readAtom(threadRef));
  return cards.map((card) => (
    <Card key={`${card.environmentId}:${card.id}`} card={card} onDone={refresh} />
  ));
}

function Card({ card, onDone }: { readonly card: StepCard; readonly onDone: () => void }) {
  const m = useMessages();
  const labels = stepCardLabels(m);
  const canOperate = useEnvironmentScope(card.environmentId, AuthOrchestrationOperateScope);
  const act = useAtomCommand(atoms.act, { reportFailure: false });
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const { code, link } = card;
  const done = async () => {
    setBusy(true);
    setFailed(false);
    const result = await act({
      environmentId: card.environmentId,
      input: { act: "stepDone", id: card.id },
    });
    setBusy(false);
    const saved =
      result._tag === "Success" &&
      result.value.act === "stepDone" &&
      result.value.answer.state !== "unreadable";
    if (saved) onDone();
    else setFailed(true);
  };
  return (
    <View
      accessibilityRole="alert"
      className="mx-3 mb-2 gap-1 rounded-xl border border-warning-foreground/25 bg-screen p-3"
    >
      <Text className="text-sm font-t3-medium text-foreground">{card.step}</Text>
      <Text className="text-sm text-foreground-muted">{stepCardFrom(card, m)}</Text>
      {card.why ? <Text className="text-sm text-foreground">{card.why}</Text> : null}
      {code === undefined ? null : (
        <Text selectable className="text-sm text-foreground">
          {code}
        </Text>
      )}
      <View className="-mb-3 -mt-2 flex-row flex-wrap gap-x-4">
        {link === undefined ? null : (
          <Action label={labels.openLink} onPress={() => void tryOpenExternalUrl(link)} />
        )}
        {code === undefined ? null : (
          <Action
            label={labels.copy}
            onPress={() => copyTextWithHaptic(code, { target: "step code" })}
          />
        )}
        {canOperate ? (
          <Action label={labels.done} disabled={busy} onPress={() => void done()} />
        ) : null}
      </View>
      {failed ? (
        <Text accessibilityRole="alert" className="text-sm text-danger-foreground">
          {labels.failed}
        </Text>
      ) : null}
    </View>
  );
}

function Action({
  label,
  disabled = false,
  onPress,
}: {
  readonly label: string;
  readonly disabled?: boolean;
  readonly onPress: () => void;
}) {
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ disabled }}
      disabled={disabled}
      hitSlop={{ left: 8, right: 8 }}
      onPress={onPress}
      className="min-h-11 justify-center active:opacity-70"
    >
      <Text
        className={
          disabled
            ? "text-sm font-t3-medium text-foreground-muted"
            : "text-sm font-t3-medium text-primary"
        }
      >
        {label}
      </Text>
    </Pressable>
  );
}
