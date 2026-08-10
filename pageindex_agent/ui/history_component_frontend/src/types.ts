export type Citation = {
  citationId: string;
  documentName: string;
  physicalPage: number | null;
  startLine: number | null;
  endLine: number | null;
  assetId: string | null;
  availability: string;
};

export type Message = {
  messageId: string;
  turnId: string;
  role: "user" | "assistant";
  content: string;
  citations: Citation[];
};

export type ProgressEvent = {
  kind: string;
  message: string;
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
  path: (string | number)[];
  message: string;
  itemIds: string[];
  evidenceIds: string[];
};

export type TerminalSubmissionFailure = {
  attempt: number;
  issues: TerminalSubmissionIssue[];
};

export type Execution = {
  attemptId: string | null;
  attemptNumber: number | null;
  publicStatus: "running" | "paused" | "recoverable_error" | "unrecoverable_error" | "completed";
  primaryAction: "pause" | "continue" | "resume_from_checkpoint" | null;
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
  status: "running" | "completed" | "failed" | "interrupted";
  outcome: string | null;
  failure: Failure | null;
  progressEvents: ProgressEvent[];
  messages: Message[];
  execution: Execution;
};

export type HistoryPayload = {
  conversationId: string;
  turns: Turn[];
};

export type ComponentEvent = {
  type: "retry";
  turnId: string;
};
