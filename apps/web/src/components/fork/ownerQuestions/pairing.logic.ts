/**
 * Fork: pairing steps that wait on the owner: a saved machine where this device waits for approval,
 * and a machine link that expired or ends within 5 days (upstream's `peerLinkHealth`). A link that
 * is only unreachable or failing is left out: no new pairing code fixes it.
 */
/* oxlint-disable t3code/no-untranslated-copy -- Fork: the Waiting on you page is the fork's own and its text is English only; upstream's translation catalogs hold no fork keys. */
import type { EnvironmentConnectionPhase } from "@t3tools/client-runtime/connection";
import { peerLinkHealth } from "@t3tools/client-runtime/state/peerLinks";
import type { EnvironmentId, PeerLinkSummary } from "@t3tools/contracts";
import type * as DateTime from "effect/DateTime";

export interface PairingMachine {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  /** Whether the owner keeps this saved machine switched on in this app. */
  readonly enabled: boolean;
  readonly phase: EnvironmentConnectionPhase;
  readonly awaitingApproval: boolean;
  /** The connection's own words (where to approve, the code), when it gave some. */
  readonly detail: string | null;
}

/** A connected machine whose links were asked for: their list, or why there is none yet. */
export interface PairingHost {
  readonly environmentId: EnvironmentId;
  readonly label: string;
  readonly links: ReadonlyArray<PeerLinkSummary> | "loading" | "failed";
}

export interface ApprovalWait {
  readonly environmentId: EnvironmentId;
  readonly machineLabel: string;
  readonly step: string;
  readonly detail: string | null;
}

export interface LinkWait {
  readonly hostEnvironmentId: EnvironmentId;
  readonly hostLabel: string;
  readonly linkedEnvironmentId: EnvironmentId;
  readonly linkedLabel: string;
  /** Days left before it ends, or null once it has ended. */
  readonly expiresInDays: number | null;
  readonly title: string;
  readonly step: string;
}

export interface PairingView {
  readonly approvals: ReadonlyArray<ApprovalWait>;
  readonly links: ReadonlyArray<LinkWait>;
  /** Labels of connected machines whose link list could not be read. */
  readonly unreadHosts: ReadonlyArray<string>;
  readonly count: number;
}

const byText = (a: string, b: string) => a.localeCompare(b);

function approvalWait(machine: PairingMachine): ApprovalWait | null {
  if (!machine.enabled || machine.phase !== "reconnecting" || !machine.awaitingApproval) {
    return null;
  }
  return {
    environmentId: machine.environmentId,
    machineLabel: machine.label,
    step: `Approve this device on ${machine.label}, in its Settings → Connections, or from another device signed in to it.`,
    detail: machine.detail?.trim() || null,
  };
}

function linkWait(host: PairingHost, link: PeerLinkSummary, now: DateTime.Utc): LinkWait | null {
  const health = peerLinkHealth(link, now);
  const expired = health.kind === "expired";
  const daysLeft = health.kind === "reachable" ? health.expiresInDays : null;
  if (!expired && daysLeft === null) return null;
  const renew = `Link ${link.label} from ${host.label} again with a new pairing code from ${link.label}`;
  return {
    hostEnvironmentId: host.environmentId,
    hostLabel: host.label,
    linkedEnvironmentId: link.environmentId,
    linkedLabel: link.label,
    expiresInDays: expired ? null : daysLeft,
    title: expired
      ? `${host.label}'s link to ${link.label} expired`
      : `${host.label}'s link to ${link.label} expires in ${daysLeft === 1 ? "1 day" : `${daysLeft} days`}`,
    step: expired
      ? `${renew}. Agents on ${host.label} cannot work on ${link.label} until then.`
      : `${renew} before then.`,
  };
}

export function pairingWaits(input: {
  readonly machines: ReadonlyArray<PairingMachine>;
  readonly hosts: ReadonlyArray<PairingHost>;
  readonly now: DateTime.Utc;
}): PairingView {
  const approvals = input.machines
    .map(approvalWait)
    .filter((row): row is ApprovalWait => row !== null)
    .toSorted(
      (a, b) => byText(a.machineLabel, b.machineLabel) || byText(a.environmentId, b.environmentId),
    );
  const links: LinkWait[] = [];
  const unreadHosts: string[] = [];
  for (const host of input.hosts) {
    if (host.links === "failed") {
      unreadHosts.push(host.label);
      continue;
    }
    if (host.links === "loading") continue;
    for (const link of host.links) {
      const row = linkWait(host, link, input.now);
      if (row !== null) links.push(row);
    }
  }
  links.sort(
    (a, b) =>
      byText(a.hostLabel, b.hostLabel) ||
      byText(a.linkedLabel, b.linkedLabel) ||
      byText(a.linkedEnvironmentId, b.linkedEnvironmentId),
  );
  return {
    approvals,
    links,
    unreadHosts: unreadHosts.toSorted(byText),
    count: approvals.length + links.length,
  };
}
