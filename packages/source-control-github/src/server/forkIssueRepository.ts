import { IssueTrackerKind } from "@t3tools/contracts/issue";
import { isGitHubIssueRepository } from "@t3tools/contracts/settings";
import { IssueTrackerError } from "@t3tools/source-control-core/server/IssueTracker";
import * as Effect from "effect/Effect";
import * as Schema from "effect/Schema";

import type { GitHubApiError } from "./GitHubRequestPolicy.ts";
import type { GitHubRest } from "./GitHubRest.ts";

const decode = Schema.decodeUnknownEffect(
  Schema.fromJsonString(Schema.Struct({ full_name: Schema.String })),
);

/** GitHub follows renames. Check the returned name before using a Settings repository. */
export const readIssueRepository = (
  api: GitHubRest["Service"],
  fail: (error: GitHubApiError) => IssueTrackerError,
) =>
  Effect.fn("GitHubIssueTracker.repositoryName")(function* (scope: string) {
    const invalid = () =>
      new IssueTrackerError({
        tracker: IssueTrackerKind.make("github"),
        operation: "repositoryName",
        reason: "failed",
        detail: "GitHub could not confirm the repository name.",
      });
    if (!isGitHubIssueRepository(scope)) return yield* invalid();
    const response = yield* api
      .rest({
        host: "github.com",
        operation: "repositoryName",
        path: `repos/${scope}`,
      })
      .pipe(Effect.mapError(fail));
    const result = yield* decode(response.body).pipe(Effect.mapError(invalid));
    return result.full_name;
  });
