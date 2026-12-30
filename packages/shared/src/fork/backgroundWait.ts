import {
  isDelegatedAppThread,
  type OrchestrationV2PendingBackgroundTask as Task,
  type OrchestrationV2ThreadShell as Shell,
} from "@t3tools/contracts/orchestrationV2";

// Older servers allowed helpers to mark commands. Keep the wait and its wake on replay.
const withoutMark = (task: Task): Task => {
  if (!task.needsUserAction) return task;
  const { needsUserAction: _mark, needsUserActionAt: _at, ...rest } = task;
  return rest;
};

export function clearHelperWaitMarks(
  owner: Pick<Shell, "lineage" | "delegatedFrom">,
  tasks: Map<string, Task>,
) {
  if (!isDelegatedAppThread(owner)) return;
  for (const [id, task] of tasks) {
    if (task.needsUserAction) tasks.set(id, withoutMark(task));
  }
}

export function normalizeHelperWaits(thread: Shell): Shell {
  const tasks = thread.pendingBackgroundTasks;
  return tasks?.some((task) => task.needsUserAction) && isDelegatedAppThread(thread)
    ? { ...thread, pendingBackgroundTasks: tasks.map(withoutMark) }
    : thread;
}
