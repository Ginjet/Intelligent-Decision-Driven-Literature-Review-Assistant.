export type ApiErrorShape = {
  code: string;
  message: string;
  details?: Record<string, unknown>;
};

export class ApiError extends Error {
  code: string;
  details: Record<string, unknown>;
  status: number;

  constructor(error: ApiErrorShape, status = 500) {
    super(error.message);
    this.name = "ApiError";
    this.code = error.code;
    this.details = error.details ?? {};
    this.status = status;
  }
}

export type Envelope<T> = {
  conversationId?: string;
  turnId?: string;
  attemptId?: string;
  status?: string;
  data?: T;
  error?: ApiErrorShape;
};

export type Citation = {
  citationId: string;
  docId: string;
  documentRevision: string;
  documentName: string;
  sourceKind: "markdown_lines" | "pdf_page" | "rendered_page" | "asset";
  nodeId?: string | null;
  physicalPage?: number | null;
  startLine?: number | null;
  endLine?: number | null;
  assetId?: string | null;
  availability: "current" | "stale" | "deleted" | "unknown";
  provenance: "current_turn" | "history_turn";
  sourceTurnId?: string | null;
  sourceCitationId?: string | null;
};

export type AnswerBlock = {
  text: string;
  source: "current_evidence" | "history_evidence" | "history_recall" | "model_judgment";
  citationIds: string[];
};

export type Message = {
  messageId: string;
  turnId: string;
  role: "user" | "assistant";
  content: string;
  citations: Citation[];
  answerBlocks: AnswerBlock[];
  createdAt: string;
};

export type ResearchLocator = {
  documents?: string[];
  pages?: number[];
  lineRanges?: Array<{ start: number; end: number }>;
  sourceKinds?: string[];
};

export type ProgressEvent = {
  kind: string;
  message: string;
  toolName?: string | null;
  objective?: string | null;
  locator?: ResearchLocator;
  effect?: Record<string, unknown>;
  observationCount?: number;
  budget?: Record<string, unknown>;
  errorCode?: string | null;
  retryable?: boolean | null;
};

export type Failure = {
  failureCode: string;
  retryable: boolean;
  publicMessage: string;
  terminalAttempts: TerminalSubmissionFailure[];
};

export type TerminalSubmissionIssue = {
  code: string;
  stage: string;
  path: Array<string | number>;
  message: string;
  itemIds: string[];
  evidenceIds: string[];
};

export type TerminalSubmissionFailure = {
  attempt: number;
  issues: TerminalSubmissionIssue[];
};

export type ExecutionPublicStatus = "running" | "paused" | "recoverable_error" | "unrecoverable_error" | "completed";
export type PrimaryAction = "pause" | "continue" | "resume_from_checkpoint" | null;

export type ExecutionView = {
  attemptId: string | null;
  attemptNumber: number | null;
  publicStatus: ExecutionPublicStatus;
  primaryAction: PrimaryAction;
  checkpointAvailable: boolean;
  status: string | null;
  errorCode: string | null;
  errorMessage: string | null;
};

export type Turn = {
  turnId: string;
  conversationId: string;
  turnNumber: number;
  retryOfTurnId: string | null;
  status: "running" | "paused" | "completed" | "failed" | "interrupted";
  scopeDocIds: string[];
  outcome: string | null;
  researchStatus: string | null;
  stopReason: string | null;
  observedRevisions: Record<string, string>;
  failure: Failure | null;
  progressEvents: ProgressEvent[];
  messages: Message[];
  startedAt: string;
  finishedAt: string | null;
  execution: ExecutionView;
};

export type Document = {
  docId: string;
  revision: string;
  documentRevision: string;
  type: "pdf" | "md" | string;
  name: string;
  description: string;
  pageCount?: number | null;
  lineCount?: number | null;
  availability: string;
};

export type Conversation = {
  conversationId: string;
  title: string;
  scopeDocIds: string[];
  createdAt: string;
  updatedAt: string;
  turnCount: number;
  activeStatus: "idle" | "running" | "paused" | string;
};

export type ModelProfile = {
  profileId: string;
  displayName: string;
  provider: "openai" | "deepseek" | "openai-compatible";
  model: string;
  credentialStatus: "configured" | "missing";
  capabilities: {
    vision: boolean;
    structuredOutput: boolean;
    toolCalling: boolean;
  };
};

export type ModelSelection = {
  activeProfileId: string;
  pendingProfileId: string | null;
  selectedProfileId: string;
  items: ModelProfile[];
  appliesTo?: "next_turn";
  activeTurnId?: string | null;
};

export type BootstrapData = {
  conversations: Conversation[];
  documents: Document[];
  scope: { conversationId: string | null; docIds: string[]; documents: Document[]; empty: boolean };
  currentConversationId: string | null;
  capabilities: { sse: boolean; pause: boolean; evidence: boolean; trace: boolean };
};

export type BootstrapResponse = Envelope<BootstrapData>;
export type TurnResponse = Envelope<Turn>;
export type WorkspaceEvent = {
  id: string;
  event: string;
  turnId: string;
  attemptId: string;
  seq: number;
  createdAt: string;
  data: Record<string, unknown>;
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { Accept: "application/json", ...(init?.headers ?? {}) },
  });
  const payload = (await response.json().catch(() => ({}))) as Envelope<T>;
  if (!response.ok || payload.error) {
    throw new ApiError(payload.error ?? { code: "http_error", message: "The workspace request failed." }, response.status);
  }
  return payload.data as T;
}

export const api = {
  bootstrap: () => request<BootstrapData>("/api/v1/bootstrap"),
  models: () => request<ModelSelection>("/api/v1/models"),
  selectModel: (profileId: string) => request<ModelSelection>("/api/v1/models/selection", { method: "PUT", body: JSON.stringify({ profileId }), headers: { "Content-Type": "application/json" } }),
  conversations: () => request<{ items: Conversation[] }>("/api/v1/conversations"),
  createConversation: (title = "New research") => request<Conversation>("/api/v1/conversations", { method: "POST", body: JSON.stringify({ title }), headers: { "Content-Type": "application/json" } }),
  renameConversation: (id: string, title: string) => request<Conversation>(`/api/v1/conversations/${id}`, { method: "PATCH", body: JSON.stringify({ title }), headers: { "Content-Type": "application/json" } }),
  deleteConversation: (id: string) => request<{ deleted: boolean }>(`/api/v1/conversations/${id}`, { method: "DELETE" }),
  documents: () => request<{ items: Document[] }>("/api/v1/documents"),
  uploadDocument: (file: File) => {
    const body = new FormData();
    body.append("file", file);
    body.append("mode", "auto");
    return request<Document>("/api/v1/documents", { method: "POST", body });
  },
  deleteDocument: (id: string) => request<Record<string, unknown>>(`/api/v1/documents/${id}`, { method: "DELETE" }),
  deleteDocuments: (ids: string[]) => request<{ deletedCount: number; documentIds: string[] }>("/api/v1/documents/batch-delete", { method: "POST", body: JSON.stringify({ documentIds: ids }), headers: { "Content-Type": "application/json" } }),
  scope: (conversationId: string) => request<{ docIds: string[]; documents: Document[]; empty: boolean }>(`/api/v1/conversations/${conversationId}/scope`),
  setScope: (conversationId: string, docIds: string[]) => request<{ docIds: string[] }>(`/api/v1/conversations/${conversationId}/scope`, { method: "PUT", body: JSON.stringify({ docIds }), headers: { "Content-Type": "application/json" } }),
  turns: (conversationId: string) => request<{ items: Turn[]; offset: number; limit: number }>(`/api/v1/conversations/${conversationId}/turns?offset=0&limit=200`),
  turn: (turnId: string) => request<Turn>(`/api/v1/turns/${turnId}`),
  submit: (conversationId: string, question: string, commandId: string) => request<{ turnId: string; attemptId: string; scopeDocIds: string[] }>(`/api/v1/conversations/${conversationId}/turns`, { method: "POST", body: JSON.stringify({ question, commandId }), headers: { "Content-Type": "application/json" } }),
  command: (turnId: string, attemptId: string, command: "pause" | "resume", commandId: string) => request<{ turnId: string; attemptId: string; attemptNumber?: number; status: string }>(`/api/v1/turns/${turnId}/attempts/${attemptId}/${command}`, { method: "POST", body: JSON.stringify({ commandId }), headers: { "Content-Type": "application/json" } }),
  rewrite: (turnId: string, question: string, commandId: string) => request<{ turnId: string; attemptId: string }>(`/api/v1/turns/${turnId}/rewrite`, { method: "POST", body: JSON.stringify({ question, commandId }), headers: { "Content-Type": "application/json" } }),
  preview: (citationId: string) => request<Record<string, unknown>>(`/api/v1/citations/${citationId}/preview`),
  trace: (turnId: string) => request<{ items: WorkspaceEvent[]; redacted: boolean }>(`/api/v1/turns/${turnId}/trace`),
  exportTrace: (turnId: string) => request<{ fileName: string; eventCount: number }>(`/api/v1/turns/${turnId}/trace/export`, { method: "POST" }),
};

export function commandId(prefix: string): string {
  return `${prefix}_${crypto.randomUUID()}`;
}
