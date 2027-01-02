/**
 * Fork (issue 3377): above the composer, each step this thread's work waits on a person for: what to
 * do, which thread asks, since when, and *Mark done*. As in apps/mobile.
 */
import { useAtomRefresh, useAtomValue } from "@effect/atom-react";
import {
  createStepCardAtoms,
  type StepCard,
  stepCardFrom,
  stepCardLabels,
} from "@t3tools/client-runtime/fork/step-cards";
import { runAtomCommand } from "@t3tools/client-runtime/state/runtime";
import { AuthOrchestrationOperateScope, type ScopedThreadRef } from "@t3tools/contracts";
import { Text, View } from "nitro-ui-renderer";
import { useState } from "react";

import { connectionAtomRuntime } from "../../connection/runtime.ts";
import { useMessages } from "../../i18n/messages.ts";
import { openUrl } from "../../platform/native.ts";
import { appAtomRegistry } from "../../state/registry.ts";
import { useEnvironmentScope } from "../../state/server.ts";
import { Pressable } from "../../ui/Pressable.tsx";
import { useTheme } from "../../ui/theme.ts";
import { copyText } from "../../ui/uikit.ts";

const atoms = createStepCardAtoms(connectionAtomRuntime);

export function ForkStepCards({ threadRef }: { readonly threadRef: ScopedThreadRef }) {
  const cards = useAtomValue(atoms.cardsAtom(threadRef));
  const refresh = useAtomRefresh(atoms.readAtom(threadRef));
  return cards.map((card) => (
    <Card key={`${card.environmentId}:${card.id}`} card={card} onDone={refresh} />
  ));
}

function Card({ card, onDone }: { readonly card: StepCard; readonly onDone: () => void }) {
  const theme = useTheme();
  const m = useMessages();
  const labels = stepCardLabels(m);
  const canOperate = useEnvironmentScope(card.environmentId, AuthOrchestrationOperateScope);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const { code, link } = card;
  const done = async () => {
    setBusy(true);
    setFailed(false);
    const result = await runAtomCommand(
      appAtomRegistry,
      atoms.act,
      { environmentId: card.environmentId, input: { act: "stepDone", id: card.id } },
      { reportFailure: false },
    );
    setBusy(false);
    const saved =
      result._tag === "Success" &&
      result.value.act === "stepDone" &&
      result.value.answer.state !== "unreadable";
    if (saved) onDone();
    else setFailed(true);
  };
  const action = (label: string, disabled: boolean, onPress: () => void) => (
    <Pressable
      disabled={disabled}
      layout={{ minHeight: 44, justifyContent: "center" }}
      onPress={onPress}
    >
      <Text fontSize={14} fontWeight="medium" color={disabled ? theme.muted : theme.primary}>
        {label}
      </Text>
    </Pressable>
  );
  return (
    <View
      layout={{ marginLeft: 12, marginRight: 12, marginBottom: 8, padding: 12, gap: 4 }}
      style={{ background: theme.screen, cornerRadius: 12 }}
    >
      <Text fontSize={14} fontWeight="medium" color={theme.foreground}>
        {card.step}
      </Text>
      <Text fontSize={14} color={theme.muted}>
        {stepCardFrom(card, m)}
      </Text>
      {card.why ? (
        <Text fontSize={14} color={theme.foreground}>
          {card.why}
        </Text>
      ) : null}
      {code === undefined ? null : (
        <Text fontSize={14} color={theme.foreground}>
          {code}
        </Text>
      )}
      <View layout={{ flexDirection: "row", flexWrap: "wrap", columnGap: 16 }}>
        {link === undefined ? null : action(labels.openLink, false, () => openUrl(link))}
        {code === undefined ? null : action(labels.copy, false, () => copyText(code))}
        {canOperate ? action(labels.done, busy, () => void done()) : null}
      </View>
      {failed ? (
        <Text fontSize={14} color={theme.danger}>
          {labels.failed}
        </Text>
      ) : null}
    </View>
  );
}
