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
};

export type HistoryPayload = {
  conversationId: string;
  turns: Turn[];
};

export type ComponentEvent = {
  type: "retry";
  turnId: string;
};
