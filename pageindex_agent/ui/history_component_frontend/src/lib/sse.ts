import type { WorkspaceEvent } from "./api";

const EVENT_NAMES = ["state", "phase", "action", "evidence", "checkpoint", "output", "answer", "complete", "error", "paused"];
const TERMINAL_EVENTS = new Set(["complete", "error", "paused"]);

export function connectResearchStream(
  turnId: string,
  attemptId: string,
  onEvent: (event: WorkspaceEvent) => void,
  onError: () => void,
): () => void {
  const lastEventId = sessionStorage.getItem(`agent:last-event:${attemptId}`);
  const query = lastEventId ? `?lastEventId=${encodeURIComponent(lastEventId)}` : "";
  const source = new EventSource(`/api/v1/turns/${turnId}/attempts/${attemptId}/events${query}`);
  let terminalReceived = false;
  const listeners = EVENT_NAMES.map((name) => {
    const listener = (message: Event) => {
      try {
        const event = JSON.parse((message as MessageEvent<string>).data) as WorkspaceEvent;
        if (!event?.id || event.attemptId !== attemptId) return;
        sessionStorage.setItem(`agent:last-event:${attemptId}`, event.id);
        if (TERMINAL_EVENTS.has(event.event)) {
          terminalReceived = true;
          source.close();
        }
        onEvent(event);
      } catch {
        onError();
      }
    };
    source.addEventListener(name, listener);
    return [name, listener] as const;
  });
  source.onerror = () => {
    if (!terminalReceived) onError();
  };
  return () => {
    for (const [name, listener] of listeners) source.removeEventListener(name, listener);
    source.close();
  };
}
