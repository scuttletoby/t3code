/* oxlint-disable t3code/no-untranslated-copy -- Fork settings use English outside upstream's catalogs. */
import { useAtomValue } from "@effect/atom-react";
import {
  issueTrackerBindings,
  issueTrackerConnectFailure,
} from "@t3tools/client-runtime/state/issue-trackers";
import { squashAtomCommandFailure } from "@t3tools/client-runtime/state/runtime";
import { type EnvironmentId, type ProjectId } from "@t3tools/contracts/baseSchemas";
import { IssueTrackerKind, type IssueTrackerConnectionList } from "@t3tools/contracts/issue";
import { isGitHubIssueRepository } from "@t3tools/contracts/settings";
import { useId, useState } from "react";

import { useProjects } from "../../../state/entities";
import { issueTrackerEnvironment } from "../../../state/issueTrackers";
import { useAtomCommand } from "../../../state/use-atom-command";
import { Button } from "../../ui/button";
import { Input } from "../../ui/input";
import { SettingsRow } from "../settingsLayout";

export function GitHubIssueRepositories({
  environmentId,
  query,
}: {
  readonly environmentId: EnvironmentId;
  readonly query: { readonly data: IssueTrackerConnectionList | null; readonly isPending: boolean };
}) {
  const bindings = issueTrackerBindings(query.data);
  const projects = useProjects().filter(
    (project) =>
      project.environmentId === environmentId &&
      (project.repositoryIdentity == null || bindings[project.id]?.tracker === "github"),
  );
  const canEdit = useAtomValue(issueTrackerEnvironment.bindProject.permissionAtom(environmentId));
  if (projects.length === 0) return null;
  return (
    <div className="px-3 py-3 sm:px-4">
      <h3 className="text-sm font-medium">GitHub repository</h3>
      <p className="mt-1 text-xs text-muted-foreground">
        For projects without a Git remote, choose where to list, create and link issues on
        github.com.
      </p>
      {projects.map((project) => {
        const binding = bindings[project.id];
        const saved = binding?.tracker === "github" ? binding.scope : "";
        return (
          <RepositoryRow
            key={JSON.stringify([environmentId, project.id, binding])}
            environmentId={environmentId}
            projectId={project.id}
            title={project.title}
            saved={saved}
            hasRemote={project.repositoryIdentity != null}
            otherTracker={binding && binding.tracker !== "github" ? binding.tracker : null}
            disabled={!canEdit || query.isPending}
          />
        );
      })}
    </div>
  );
}

function RepositoryRow({
  environmentId,
  projectId,
  title,
  saved,
  hasRemote,
  otherTracker,
  disabled,
}: {
  readonly environmentId: EnvironmentId;
  readonly projectId: ProjectId;
  readonly title: string;
  readonly saved: string;
  readonly hasRemote: boolean;
  readonly otherTracker: string | null;
  readonly disabled: boolean;
}) {
  const id = useId();
  const bind = useAtomCommand(issueTrackerEnvironment.bindProject, {
    label: "set GitHub issue repository",
  });
  const [draft, setDraft] = useState(saved);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const scope = draft.trim();
  const save = async (value: string) => {
    if (saving || disabled) return;
    setSaving(true);
    setError(null);
    const result = await bind({
      environmentId,
      input: {
        projectId,
        binding: value ? { tracker: IssueTrackerKind.make("github"), scope: value } : null,
      },
    });
    setSaving(false);
    if (result._tag !== "Success")
      setError(
        issueTrackerConnectFailure(squashAtomCommandFailure(result)) ??
          "Could not save this repository.",
      );
  };
  if (otherTracker)
    return (
      <SettingsRow
        title={title}
        description={`Disconnect this project from ${otherTracker} to use GitHub instead.`}
      />
    );
  return (
    <SettingsRow
      title={<label htmlFor={id}>{title}</label>}
      description={hasRemote ? "The Git remote takes precedence." : undefined}
      control={
        <div className="w-full min-w-0 @min-[32rem]/settings-row:w-80">
          <div className="flex items-center gap-2">
            <Input
              id={id}
              size="sm"
              autoComplete="off"
              spellCheck={false}
              placeholder="owner/repo"
              value={draft}
              disabled={disabled || saving || hasRemote}
              onChange={(event) => {
                setDraft(event.target.value);
                setError(null);
              }}
            />
            {saved && (scope === saved || !scope) ? (
              <Button
                size="xs"
                variant="outline"
                disabled={disabled || saving}
                onClick={() => void save("")}
              >
                Remove
              </Button>
            ) : (
              <Button
                size="xs"
                disabled={disabled || saving || !isGitHubIssueRepository(scope)}
                onClick={() => void save(scope)}
              >
                Save
              </Button>
            )}
          </div>
          {(error || (scope && !isGitHubIssueRepository(scope))) && (
            <p role="alert" className="mt-1 text-xs text-destructive">
              {error ?? "Enter a repository as owner/repo."}
            </p>
          )}
        </div>
      }
    />
  );
}
