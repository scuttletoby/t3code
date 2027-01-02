import { scopeProjectRef } from "@t3tools/client-runtime/environment";
import { derivePhysicalProjectKey } from "@t3tools/client-runtime/state/project-grouping";
import type { EnvironmentId, ProjectId } from "@t3tools/contracts";
import { useGT } from "gt-react";
import { FolderCogIcon } from "lucide-react";
import { useState } from "react";

import type { SidebarProjectGroupMember } from "../../sidebarProjectGrouping";
import { useEnvironmentLabel } from "../../state/environments";
import { useProject } from "../../state/entities";
import { ComposerControl, ComposerControlIcon } from "../chat/ComposerControl";
import { ProjectRepositoriesSettings } from "../settings/ProjectRepositoriesSettings";
import {
  Dialog,
  DialogDescription,
  DialogHeader,
  DialogPanel,
  DialogPopup,
  DialogTitle,
} from "../ui/dialog";

export function ProjectFoldersButton(props: {
  env: EnvironmentId;
  id: ProjectId | null;
  cwd: string | null;
}) {
  const { env, id, cwd } = props;
  const environmentLabel = useEnvironmentLabel(env);
  const project = useProject(id === null ? null : scopeProjectRef(env, id));
  if (!project || project.environmentId !== env || project.id !== id || project.isScratch)
    return null;
  const key = derivePhysicalProjectKey(project);
  return (
    <CheckoutFolders
      key={JSON.stringify([env, id, key, cwd])}
      member={{ ...project, physicalProjectKey: key, environmentLabel }}
      cwd={cwd}
    />
  );
}

function CheckoutFolders({
  member,
  cwd,
}: {
  member: SidebarProjectGroupMember;
  cwd: string | null;
}) {
  const gt = useGT();
  const [open, setOpen] = useState(false);
  const title = gt`Project folders`;
  return (
    <>
      <ComposerControl
        title={title}
        aria-label={title}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen(true)}
      >
        <ComposerControlIcon icon={FolderCogIcon} />
      </ComposerControl>
      <Dialog open={open} onOpenChange={setOpen}>
        {/* The folder form is in a portal, but its submit still bubbles to the composer. */}
        <DialogPopup onSubmit={(event) => event.stopPropagation()}>
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
            <DialogDescription>
              {gt`Changes apply to all threads in this project. Agents may also access other folders.`}
            </DialogDescription>
          </DialogHeader>
          <DialogPanel>
            {cwd && cwd !== member.workspaceRoot ? (
              <div className="px-3 text-xs text-muted-foreground">
                {gt`Current folder`}{" "}
                <code className="break-all" dir="ltr">
                  {cwd}
                </code>
              </div>
            ) : null}
            <ProjectRepositoriesSettings members={[member]} />
          </DialogPanel>
        </DialogPopup>
      </Dialog>
    </>
  );
}
