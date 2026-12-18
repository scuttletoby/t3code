// Fork: the fork's CLI subcommands, loaded lazily like upstream's own (binCli.ts loads a
// subcommand's module only when its name is on the command line).

/** `t3 __fork-report`: the read-only report the go-live kit reads (cli/forkReport.ts). */
export const forkReportSubcommand = {
  name: "__fork-report",
  unlisted: true,
  load: () => import("../cli/forkReport.ts").then((m) => m.forkReportCommand),
} as const;
