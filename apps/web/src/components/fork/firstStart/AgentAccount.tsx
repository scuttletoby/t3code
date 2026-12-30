import { LOCAL_MODEL_INSTANCE } from "@t3tools/contracts/rpc";
import { type ServerProvider } from "@t3tools/contracts/server";
import { Button } from "../../ui/button";
import { T, useGT } from "gt-react";

export function AgentAccount({ provider }: { provider: ServerProvider }) {
  if (provider.instanceId === LOCAL_MODEL_INSTANCE)
    return <T>Runs on this computer, no account needed.</T>;
  switch (provider.driver) {
    case "claudeAgent":
      return <T>Use a Claude subscription or an Anthropic Console account.</T>;
    case "codex":
      return <T>Use your ChatGPT login or an OpenAI API key.</T>;
    case "antigravity":
      return <T>Use a Google account or a Gemini API key.</T>;
    case "cursor":
    case "grok":
      return <T>Requires a paid Grok Build plan.</T>;
    case "kiro":
      return <T>Use a Kiro account.</T>;
    case "muse":
      return <T>Use a Muse login or a Meta API key.</T>;
    case "fx":
      return <T>Sign in to fx with your model provider.</T>;
    case "opencode":
    case "pi":
      return <T>Account requirements depend on the model you choose.</T>;
    default:
      return <T>Account requirements depend on the agent.</T>;
  }
}

export function CompactAgentAccount({ provider }: { provider: ServerProvider }) {
  return (
    <div className="text-xs text-muted-foreground">
      <AgentAccount provider={provider} />
    </div>
  );
}

export function RegistryAccount() {
  return (
    <span className="block text-xs">
      <T>Account requirements depend on the agent.</T>
    </span>
  );
}

export function AddAgent({
  name,
  disabled,
  add,
}: {
  name: string;
  disabled: boolean;
  add: () => void;
}) {
  const gt = useGT();
  const label = gt`Add`;
  return (
    <Button
      size="xs"
      variant="outline"
      aria-label={gt`${{ action: label }}: ${{ agent: name }}`}
      disabled={disabled}
      onClick={add}
    >
      {label}
    </Button>
  );
}
