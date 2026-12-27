/* oxlint-disable t3code/no-untranslated-copy -- Fork: the fork's own warning is English only; upstream's translation catalogs hold no fork keys. */
/**
 * Fork: warnings when two enabled Codex providers would sign in to one auth.json, so a sign-in in
 * either switches the account of both. Upstream's ProviderInstanceCard.tsx and
 * AddProviderInstanceDialog.tsx render them with one line each.
 */ import { useAtomValue } from "@effect/atom-react";
import type { EnvironmentId } from "@t3tools/contracts/baseSchemas";

import { useEnvironmentSettings } from "../../../hooks/useSettings";
import { providersIgnoringCheckedAtAtom } from "../../../state/server";
import { readCodexSetupMode } from "@t3tools/client-runtime/provider-instance-settings";
import {
  type CodexSignInHome,
  codexDraftSignInHome,
  codexSignInHome,
  codexSignInSharedWith,
} from "./codexSignIn.logic";

function useCodexSignInHomes(environmentId: EnvironmentId): ReadonlyArray<CodexSignInHome> {
  const providers = useAtomValue(providersIgnoringCheckedAtAtom(environmentId));
  const instances = useEnvironmentSettings(environmentId, (settings) => settings.providerInstances);
  return providers.map((provider) => ({
    instanceId: provider.instanceId,
    name: provider.displayName ?? provider.instanceId,
    home: codexSignInHome(provider, readCodexSetupMode(instances?.[provider.instanceId]?.config)),
  }));
}

/** On a provider's card: the other enabled providers that share its Codex sign-in. */
export function CodexSharedSignInNotice(props: {
  readonly environmentId: EnvironmentId | undefined;
  readonly instanceId: string;
}) {
  return props.environmentId === undefined ? null : (
    <SharedSignInNotice environmentId={props.environmentId} instanceId={props.instanceId} />
  );
}

function SharedSignInNotice(props: {
  readonly environmentId: EnvironmentId;
  readonly instanceId: string;
}) {
  const homes = useCodexSignInHomes(props.environmentId);
  const own = homes.find((entry) => entry.instanceId === props.instanceId);
  const sharedWith = codexSignInSharedWith(own?.home ?? null, props.instanceId, homes);
  if (sharedWith.length === 0) return null;
  return (
    <span
      role="status"
      className="mt-1 block text-xs leading-snug text-warning [overflow-wrap:anywhere]"
    >
      Shares its Codex sign-in with {sharedWith.join(", ")}. Signing in here switches the account
      for those too. Give the added provider its own shadow home path, or leave its home empty.
    </span>
  );
}

/** In the add dialog: a typed home that an enabled Codex provider already signs in to. */
export function CodexHomeWarning(props: {
  readonly environmentId: EnvironmentId;
  readonly driver: string;
  readonly configDraft: Record<string, unknown>;
}) {
  const homes = useCodexSignInHomes(props.environmentId);
  const sharedWith = codexSignInSharedWith(
    codexDraftSignInHome(props.driver, props.configDraft),
    null,
    homes,
  );
  if (sharedWith.length === 0) return null;
  return (
    <p role="alert" className="text-xs leading-snug text-warning">
      {sharedWith.join(", ")} already signs in to this Codex home. Both would use one account, and
      signing in to either switches both. Leave the home empty to give this provider its own
      sign-in.
    </p>
  );
}
