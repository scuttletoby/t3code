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
  /** Where to approve: the connection's own words (with the code) when it gave some. */
  readonly step: string;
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
  readonly loading: boolean;
  readonly count: number;
}

/** One host's link list as read: a structural view of the atom's AsyncResult. */
export type PeerLinkListRead =
  | { readonly _tag: "Initial" | "Failure" }
  | {
      readonly _tag: "Success";
      readonly value: { readonly links: ReadonlyArray<PeerLinkSummary> };
    };

/** The last list read per host, kept so a reload does not blank the rows. */
export type LastPeerLinks = ReadonlyMap<EnvironmentId, ReadonlyArray<PeerLinkSummary> | "failed">;

/**
 * Pairs each host with its list read (same index). A host still loading keeps the list it had last
 * time, so a machine connecting or disconnecting (which re-reads every list) does not make the
 * rows blink. Returns the hosts and the lists to keep for the next render (`last` itself when
 * nothing changed, so a caller can keep it in state without looping).
 */
export function pairingHosts(
  hosts: ReadonlyArray<{ readonly environmentId: EnvironmentId; readonly label: string }>,
  lists: ReadonlyArray<PeerLinkListRead | undefined>,
  last: LastPeerLinks,
): { readonly hosts: ReadonlyArray<PairingHost>; readonly last: LastPeerLinks } {
  const next = new Map<EnvironmentId, ReadonlyArray<PeerLinkSummary> | "failed">();
  const paired = hosts.map((host, index): PairingHost => {
    const list = lists[index];
    const read =
      list?._tag === "Success"
        ? list.value.links
        : list?._tag === "Failure"
          ? "failed"
          : last.get(host.environmentId);
    if (read !== undefined) next.set(host.environmentId, read);
    return { environmentId: host.environmentId, label: host.label, links: read ?? "loading" };
  });
  const unchanged =
    next.size === last.size && [...next].every(([id, read]) => last.get(id) === read);
  return { hosts: paired, last: unchanged ? last : next };
}

const byText = (a: string, b: string) => a.localeCompare(b);

function approvalWait(machine: PairingMachine): ApprovalWait | null {
  if (!machine.enabled || machine.phase !== "reconnecting" || !machine.awaitingApproval) {
    return null;
  }
  const detail = machine.detail?.trim() || null;
  return {
    environmentId: machine.environmentId,
    machineLabel: machine.label,
    // The connection's own words already say "Approve this device on <machine>", so they replace
    // that sentence instead of repeating it.
    step: detail
      ? `${detail} It is in ${machine.label}'s Settings → Connections, or on another device signed in to it.`
      : `Approve this device on ${machine.label}, in its Settings → Connections, or from another device signed in to it.`,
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
    loading: input.hosts.some((host) => host.links === "loading"),
    count: approvals.length + links.length,
  };
}
