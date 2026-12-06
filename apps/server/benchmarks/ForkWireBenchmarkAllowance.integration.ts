// Fork only: room in upstream's wire benchmark ceilings for the fork fields in server settings and
// config. Each allowance is the fork's measured total under upstream's margin (remote wire +15%,
// decoded and uncompressed +8%) less upstream's ceiling; it is added to upstream's ceiling, so a
// ceiling upstream lowers still lowers the fork's.
import type {
  WireMetricCeiling,
  WireScenarioId,
  WireTransportMode,
} from "./WireTransferBenchmarkReport.integration.ts";

type Allowance = Partial<Record<WireScenarioId, Partial<WireMetricCeiling>>>;

// Measured on the fork at upstream 5812: remote config-late-discovery wire 15,521 B; settings-single-field-edit
// decoded 10,788 B (remote) and 10,792 B (uncompressed), uncompressed wire 10,814 B.
export const FORK_WIRE_ALLOWANCE: Readonly<Record<WireTransportMode, Allowance>> = {
  remote: {
    "config-late-discovery": { totalWireBytes: 2_700 },
    "settings-single-field-edit": { totalDecodedBytes: 3_800 },
  },
  uncompressed: {
    "settings-single-field-edit": { totalWireBytes: 3_800, totalDecodedBytes: 3_800 },
  },
};

// Raises upstream's ceilings in place, once, where the report module defines them.
export function raise(
  ceilings: Readonly<
    Record<WireTransportMode, Readonly<Record<WireScenarioId, WireMetricCeiling>>>
  >,
): void {
  for (const mode of Object.keys(FORK_WIRE_ALLOWANCE) as WireTransportMode[]) {
    const forMode = ceilings[mode] as Record<WireScenarioId, WireMetricCeiling>;
    for (const [id, extra] of Object.entries(FORK_WIRE_ALLOWANCE[mode]) as [
      WireScenarioId,
      Partial<WireMetricCeiling>,
    ][]) {
      const ceiling = forMode[id];
      forMode[id] = {
        totalWireBytes: ceiling.totalWireBytes + (extra.totalWireBytes ?? 0),
        totalDecodedBytes: ceiling.totalDecodedBytes + (extra.totalDecodedBytes ?? 0),
      };
    }
  }
}
