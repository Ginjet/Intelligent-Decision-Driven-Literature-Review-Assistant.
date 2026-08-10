import { create } from "zustand";
import type { Citation, ProgressEvent, WorkspaceEvent } from "../lib/api";

type InspectorMode = "evidence" | "trace";

type WorkspaceState = {
  activeTurnId: string | null;
  activeAttemptId: string | null;
  events: WorkspaceEvent[];
  selectedCitation: Citation | null;
  inspectorMode: InspectorMode;
  mobilePanel: "none" | "sessions" | "inspector";
  setActive: (turnId: string | null, attemptId: string | null) => void;
  addEvent: (event: WorkspaceEvent) => void;
  selectCitation: (citation: Citation | null) => void;
  setInspectorMode: (mode: InspectorMode) => void;
  setMobilePanel: (panel: WorkspaceState["mobilePanel"]) => void;
  resetEvents: () => void;
};

export const useWorkspaceStore = create<WorkspaceState>((set) => ({
  activeTurnId: null,
  activeAttemptId: null,
  events: [],
  selectedCitation: null,
  inspectorMode: "trace",
  mobilePanel: "none",
  setActive: (activeTurnId, activeAttemptId) => set({ activeTurnId, activeAttemptId, events: [] }),
  addEvent: (event) => set((state) => state.events.some((item) => item.id === event.id) ? state : { events: [...state.events, event] }),
  selectCitation: (selectedCitation) => set({ selectedCitation, inspectorMode: "evidence", mobilePanel: selectedCitation ? "inspector" : "none" }),
  setInspectorMode: (inspectorMode) => set({ inspectorMode }),
  setMobilePanel: (mobilePanel) => set({ mobilePanel }),
  resetEvents: () => set({ events: [] }),
}));

export function progressFromEvents(events: WorkspaceEvent[]): ProgressEvent[] {
  return events
    .filter((event) => ["phase", "action", "evidence", "checkpoint", "output", "answer", "complete", "error", "paused"].includes(event.event))
    .map(progressEventFromWorkspaceEvent);
}

export function progressEventFromWorkspaceEvent(event: WorkspaceEvent): ProgressEvent {
  const terminalMessage: Record<string, string> = {
    answer: "已生成最终回答",
    complete: "研究已完成",
    paused: "研究已停止",
  };
  const message = typeof event.data.message === "string"
    ? event.data.message
    : terminalMessage[event.event]
      ? terminalMessage[event.event]
    : typeof event.data.status === "string"
      ? event.data.status
      : "研究进度已更新。";
  return {
    kind: event.event,
    message,
    toolName: typeof event.data.toolName === "string" ? event.data.toolName : null,
    objective: typeof event.data.objective === "string" ? event.data.objective : null,
    locator: isLocator(event.data.locator) ? event.data.locator : undefined,
    effect: isRecord(event.data.effect) ? event.data.effect : undefined,
    observationCount: typeof event.data.observationCount === "number" ? event.data.observationCount : 0,
    budget: isRecord(event.data.budget) ? event.data.budget : undefined,
    errorCode: typeof event.data.errorCode === "string" ? event.data.errorCode : null,
    retryable: typeof event.data.retryable === "boolean" ? event.data.retryable : null,
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === "object" && !Array.isArray(value));
}

function isLocator(value: unknown): value is NonNullable<ProgressEvent["locator"]> {
  if (!isRecord(value)) return false;
  return ["documents", "pages", "lineRanges", "sourceKinds"].some((key) => key in value);
}
