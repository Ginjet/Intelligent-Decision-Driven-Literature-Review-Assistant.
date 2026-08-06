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
    .filter((event) => ["phase", "action", "evidence", "checkpoint", "output"].includes(event.event))
    .map((event) => ({
      kind: event.event,
      message: typeof event.data.message === "string" ? event.data.message : "研究进度已更新。",
      toolName: typeof event.data.toolName === "string" ? event.data.toolName : null,
      errorCode: typeof event.data.errorCode === "string" ? event.data.errorCode : null,
    }));
}
