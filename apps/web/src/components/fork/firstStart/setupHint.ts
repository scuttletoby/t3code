import { toastManager } from "../../ui/toast";

export function showSetupHint(
  event: { preventDefault(): void } | undefined,
  title: string,
  label: string,
  onClick: () => void,
) {
  event?.preventDefault();
  toastManager.add({ id: "agent-setup", title, actionProps: { children: label, onClick } });
  return false;
}
