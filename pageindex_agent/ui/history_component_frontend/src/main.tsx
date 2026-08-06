import { QueryClient, QueryClientProvider, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import {
  Archive,
  ArrowDown,
  BookOpen,
  Check,
  ChevronDown,
  CircleAlert,
  FilePlus2,
  FileText,
  FolderOpen,
  GripVertical,
  History,
  LoaderCircle,
  Menu,
  MoreHorizontal,
  Pause,
  Pencil,
  Play,
  Plus,
  RotateCcw,
  Send,
  Settings2,
  ShieldAlert,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { FormEvent, KeyboardEvent, useEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, useSearchParams } from "react-router-dom";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, ApiError, commandId, type Citation, type Conversation, type Document, type Message, type Turn, type WorkspaceEvent } from "./lib/api";
import { connectResearchStream } from "./lib/sse";
import { progressFromEvents, useWorkspaceStore } from "./state/workspaceStore";
import "./styles.css";

const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 5_000, retry: 1 } } });

const STATUS_LABEL: Record<Turn["status"], string> = {
  running: "研究中",
  paused: "已暂停",
  completed: "已完成",
  failed: "需要重试",
  interrupted: "已中断",
};

const DEFAULT_INSPECTOR_WIDTH = 322;
const MIN_INSPECTOR_WIDTH = 280;
const MAX_INSPECTOR_WIDTH = 520;
const INSPECTOR_WIDTH_STORAGE_KEY = "pageindex.inspector-width";

function clampInspectorWidth(value: number): number {
  return Math.min(MAX_INSPECTOR_WIDTH, Math.max(MIN_INSPECTOR_WIDTH, value));
}

function loadInspectorWidth(): number {
  if (typeof window === "undefined") return DEFAULT_INSPECTOR_WIDTH;
  try {
    const stored = Number(window.localStorage.getItem(INSPECTOR_WIDTH_STORAGE_KEY));
    return Number.isFinite(stored) ? clampInspectorWidth(stored) : DEFAULT_INSPECTOR_WIDTH;
  } catch {
    return DEFAULT_INSPECTOR_WIDTH;
  }
}

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <WorkspaceApp />
      </BrowserRouter>
    </QueryClientProvider>
  );
}

function WorkspaceApp() {
  const [searchParams, setSearchParams] = useSearchParams();
  const queryCache = useQueryClient();
  const [conversationId, setConversationId] = useState<string | null>(searchParams.get("conversationId"));
  const [error, setError] = useState<ApiError | null>(null);
  const [isCreating, setIsCreating] = useState(false);
  const activeAttemptId = useWorkspaceStore((state) => state.activeAttemptId);
  const activeTurnId = useWorkspaceStore((state) => state.activeTurnId);
  const mobilePanel = useWorkspaceStore((state) => state.mobilePanel);
  const addEvent = useWorkspaceStore((state) => state.addEvent);
  const setActive = useWorkspaceStore((state) => state.setActive);
  const [inspectorWidth, setInspectorWidth] = useState(loadInspectorWidth);
  const [resizeStart, setResizeStart] = useState<{ clientX: number; width: number } | null>(null);

  const bootstrap = useQuery({ queryKey: ["bootstrap"], queryFn: api.bootstrap });
  const conversations = bootstrap.data?.conversations ?? [];
  const selectedConversation = conversations.find((item) => item.conversationId === conversationId) ?? conversations[0] ?? null;
  const currentId = selectedConversation?.conversationId ?? null;
  const turns = useQuery({
    queryKey: ["turns", currentId],
    queryFn: () => api.turns(currentId!),
    enabled: Boolean(currentId),
    refetchInterval: activeTurnId ? 2_000 : false,
  });

  useEffect(() => {
    if (!conversationId && currentId) setConversationId(currentId);
    if (currentId && searchParams.get("conversationId") !== currentId) {
      setSearchParams((previous) => {
        previous.set("conversationId", currentId);
        return previous;
      }, { replace: true });
    }
  }, [conversationId, currentId, searchParams, setSearchParams]);

  useEffect(() => {
    if (!activeTurnId || !activeAttemptId) return;
    return connectResearchStream(
      activeTurnId,
      activeAttemptId,
      (event) => {
        addEvent(event);
        if (["complete", "error", "paused"].includes(event.event)) {
          void queryCache.invalidateQueries({ queryKey: ["turns"] });
          void queryCache.invalidateQueries({ queryKey: ["bootstrap"] });
        }
      },
      () => setError(new ApiError({ code: "sse_disconnected", message: "研究流已断开，刷新后会从公开快照恢复。" }, 503)),
    );
  }, [activeAttemptId, activeTurnId, addEvent, queryCache]);

  useEffect(() => {
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        useWorkspaceStore.getState().setMobilePanel("none");
        useWorkspaceStore.getState().selectCitation(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  useEffect(() => {
    try {
      window.localStorage.setItem(INSPECTOR_WIDTH_STORAGE_KEY, String(inspectorWidth));
    } catch {
      // Local storage can be unavailable in privacy-restricted browsers.
    }
  }, [inspectorWidth]);

  useEffect(() => {
    if (!resizeStart) return;
    const onPointerMove = (event: globalThis.PointerEvent) => {
      setInspectorWidth(clampInspectorWidth(resizeStart.width + resizeStart.clientX - event.clientX));
    };
    const stopResizing = () => setResizeStart(null);
    window.addEventListener("pointermove", onPointerMove);
    window.addEventListener("pointerup", stopResizing);
    window.addEventListener("pointercancel", stopResizing);
    return () => {
      window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("pointerup", stopResizing);
      window.removeEventListener("pointercancel", stopResizing);
    };
  }, [resizeStart]);

  const beginInspectorResize = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (window.matchMedia("(max-width: 840px)").matches) return;
    event.preventDefault();
    setResizeStart({ clientX: event.clientX, width: inspectorWidth });
  };

  const selectConversation = (id: string) => {
    setConversationId(id);
    setSearchParams({ conversationId: id });
    setActive(null, null);
    useWorkspaceStore.getState().setMobilePanel("none");
  };

  const createConversation = async () => {
    setIsCreating(true);
    try {
      const created = await api.createConversation();
      await queryCache.invalidateQueries({ queryKey: ["bootstrap"] });
      selectConversation(created.conversationId);
    } catch (cause) {
      setError(asApiError(cause));
    } finally {
      setIsCreating(false);
    }
  };

  const beginResearch = (turnId: string, attemptId: string) => {
    setActive(turnId, attemptId);
    if (currentId) void queryCache.invalidateQueries({ queryKey: ["turns", currentId] });
  };

  if (bootstrap.isLoading) return <StatusScreen label="正在打开工作区" />;
  if (bootstrap.isError) return <StatusScreen label="工作区不可用" detail={asApiError(bootstrap.error).message} danger />;

  return (
    <div className={`workspace-app${resizeStart ? " is-resizing" : ""}`}>
      <header className="mobile-topbar">
        <button className="icon-button" title="打开会话" aria-label="打开会话" onClick={() => useWorkspaceStore.getState().setMobilePanel("sessions")} type="button"><Menu size={18} /></button>
        <span className="mobile-title">研究工作台</span>
        <button className="icon-button" title="打开检查器" aria-label="打开检查器" onClick={() => useWorkspaceStore.getState().setMobilePanel("inspector")} type="button"><MoreHorizontal size={18} /></button>
      </header>
      <div className="workspace-grid" style={{ "--inspector-width": `${inspectorWidth}px` } as CSSProperties}>
        <aside className={`sessions-rail ${mobilePanel === "sessions" ? "is-mobile-open" : ""}`}>
          <SessionsPanel
            conversations={conversations}
            currentId={currentId}
            isCreating={isCreating}
            onCreate={createConversation}
            onSelect={selectConversation}
            onError={setError}
            documents={bootstrap.data?.documents ?? []}
          />
        </aside>
        <main className="research-column">
          <WorkspaceHeader conversation={selectedConversation} documents={bootstrap.data?.documents ?? []} onError={setError} onRefresh={() => void queryCache.invalidateQueries({ queryKey: ["bootstrap"] })} />
          {error && <div className="error-banner" role="alert"><CircleAlert size={16} /><span><strong>{error.code}</strong>{error.message}</span><button className="icon-button subtle" aria-label="关闭错误" title="关闭错误" onClick={() => setError(null)} type="button"><X size={15} /></button></div>}
          {currentId ? (
            <ResearchColumn
              conversationId={currentId}
              turns={turns.data?.items ?? []}
              isLoading={turns.isLoading}
              onError={setError}
              onActive={beginResearch}
              onRefresh={() => { void turns.refetch(); void queryCache.invalidateQueries({ queryKey: ["bootstrap"] }); }}
            />
          ) : (
            <EmptyWorkspace onCreate={createConversation} />
          )}
        </main>
        <aside className={`inspector-rail ${mobilePanel === "inspector" ? "is-mobile-open" : ""}`}>
          <div
            className="inspector-resize-handle"
            role="separator"
            aria-label="调整检查器宽度"
            aria-orientation="vertical"
            aria-valuemin={MIN_INSPECTOR_WIDTH}
            aria-valuemax={MAX_INSPECTOR_WIDTH}
            aria-valuenow={inspectorWidth}
            title="拖动调整检查器宽度"
            tabIndex={0}
            onPointerDown={beginInspectorResize}
            onKeyDown={(event: KeyboardEvent<HTMLDivElement>) => {
              let nextWidth: number | null = null;
              if (event.key === "ArrowLeft") nextWidth = inspectorWidth + 16;
              if (event.key === "ArrowRight") nextWidth = inspectorWidth - 16;
              if (event.key === "Home") nextWidth = MIN_INSPECTOR_WIDTH;
              if (event.key === "End") nextWidth = MAX_INSPECTOR_WIDTH;
              if (nextWidth !== null) {
                event.preventDefault();
                setInspectorWidth(clampInspectorWidth(nextWidth));
              }
            }}
          >
            <GripVertical size={14} aria-hidden="true" />
          </div>
          <InspectorPanel activeTurnId={activeTurnId ?? turns.data?.items.at(-1)?.turnId ?? null} onError={setError} />
        </aside>
      </div>
    </div>
  );
}

function SessionsPanel({ conversations, currentId, isCreating, onCreate, onSelect, onError, documents }: { conversations: Conversation[]; currentId: string | null; isCreating: boolean; onCreate: () => void; onSelect: (id: string) => void; onError: (error: ApiError) => void; documents: Document[] }) {
  const queryCache = useQueryClient();
  const [editing, setEditing] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const rename = async (id: string) => {
    try {
      await api.renameConversation(id, title);
      setEditing(null);
      await queryCache.invalidateQueries({ queryKey: ["bootstrap"] });
    } catch (cause) { onError(asApiError(cause)); }
  };
  const remove = async (id: string) => {
    try { await api.deleteConversation(id); setSelected((items) => items.filter((item) => item !== id)); await queryCache.invalidateQueries({ queryKey: ["bootstrap"] }); }
    catch (cause) { onError(asApiError(cause)); }
  };
  const batchRemove = async () => {
    if (!selected.length) return;
    try { await fetch("/api/v1/conversations/batch-delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ conversationIds: selected }) }); setSelected([]); await queryCache.invalidateQueries({ queryKey: ["bootstrap"] }); }
    catch (cause) { onError(asApiError(cause)); }
  };
  const upload = async (file: File) => {
    try { await api.uploadDocument(file); await queryCache.invalidateQueries({ queryKey: ["bootstrap"] }); }
    catch (cause) { onError(asApiError(cause)); throw cause; }
  };
  const deleteDocument = async (id: string) => {
    try { await api.deleteDocument(id); await queryCache.invalidateQueries({ queryKey: ["bootstrap"] }); }
    catch (cause) { onError(asApiError(cause)); throw cause; }
  };
  const deleteDocuments = async (ids: string[]) => {
    try { await api.deleteDocuments(ids); await queryCache.invalidateQueries({ queryKey: ["bootstrap"] }); }
    catch (cause) { onError(asApiError(cause)); throw cause; }
  };
  return (
    <div className="sessions-panel">
      <div className="brand-lockup"><div className="brand-mark"><Sparkles size={17} /></div><div><p className="eyebrow">PAGEINDEX / AGENT</p><h1>Research desk</h1></div></div>
      <button className="primary-button new-session" disabled={isCreating} onClick={onCreate} type="button"><Plus size={16} />新建会话</button>
      <div className="rail-section-header"><span>会话</span><span className="mono">{conversations.length.toString().padStart(2, "0")}</span></div>
      <nav className="conversation-list" aria-label="会话列表">
        {conversations.length === 0 && <div className="rail-empty">还没有会话</div>}
        {conversations.map((conversation) => {
          const isSelected = conversation.conversationId === currentId;
          const isEditing = editing === conversation.conversationId;
          return <div className={`conversation-row ${isSelected ? "is-selected" : ""}`} key={conversation.conversationId}>
            <input className="selection-box" aria-label={`选择 ${conversation.title}`} checked={selected.includes(conversation.conversationId)} onChange={(event) => setSelected((items) => event.target.checked ? [...items, conversation.conversationId] : items.filter((item) => item !== conversation.conversationId))} type="checkbox" />
            {isEditing ? <input autoFocus className="inline-input" value={title} onChange={(event) => setTitle(event.target.value)} onKeyDown={(event) => { if (event.key === "Enter") void rename(conversation.conversationId); if (event.key === "Escape") setEditing(null); }} /> : <button className="conversation-button" onClick={() => onSelect(conversation.conversationId)} type="button"><span>{conversation.title}</span><small>{conversation.turnCount ? `${conversation.turnCount} 轮` : "空会话"}</small></button>}
            <div className="row-actions"><button className="icon-button subtle" aria-label={`重命名 ${conversation.title}`} title="重命名" onClick={() => { setEditing(conversation.conversationId); setTitle(conversation.title); }} type="button"><Pencil size={13} /></button><button className="icon-button subtle danger-icon" aria-label={`删除 ${conversation.title}`} title="删除" onClick={() => void remove(conversation.conversationId)} type="button"><Trash2 size={13} /></button></div>
          </div>;
        })}
      </nav>
      {selected.length > 0 && <button className="text-button danger-text" onClick={() => void batchRemove()} type="button"><Trash2 size={14} />删除已选 {selected.length}</button>}
      <DocumentsPanel documents={documents} onUpload={upload} onDelete={deleteDocument} onDeleteMany={deleteDocuments} />
      <div className="rail-footer"><span className="status-dot" />本地工作区 <span className="mono">127.0.0.1</span></div>
    </div>
  );
}

function WorkspaceHeader({ conversation, documents, onError, onRefresh }: { conversation: Conversation | null; documents: Document[]; onError: (error: ApiError) => void; onRefresh: () => void }) {
  const queryCache = useQueryClient();
  const [showDocs, setShowDocs] = useState(false);
  const scope = conversation?.scopeDocIds ?? [];
  const toggleDocument = async (docId: string) => {
    if (!conversation) return;
    try { await api.setScope(conversation.conversationId, scope.includes(docId) ? scope.filter((item) => item !== docId) : [...scope, docId]); onRefresh(); await queryCache.invalidateQueries({ queryKey: ["turns", conversation.conversationId] }); }
    catch (cause) { onError(asApiError(cause)); }
  };
  return <header className="workspace-header">
    <div><p className="eyebrow">CURRENT WORKSPACE</p><h2>{conversation?.title ?? "研究工作台"}</h2></div>
    {conversation && <div className="scope-control"><button className={`scope-button ${scope.length ? "has-scope" : ""}`} onClick={() => setShowDocs((value) => !value)} type="button"><BookOpen size={15} /><span>{scope.length ? `${scope.length} 个文档已纳入范围` : "选择研究范围"}</span><ChevronDown size={14} /></button>{showDocs && <div className="scope-menu" role="menu">{documents.length === 0 ? <div className="menu-empty">上传文档后在这里选择</div> : documents.map((document) => <label className="scope-option" key={document.docId}><input checked={scope.includes(document.docId)} onChange={() => void toggleDocument(document.docId)} type="checkbox" /><FileText size={15} /><span>{document.name}</span><small>{document.type.toUpperCase()}</small></label>)}</div>}</div>}
  </header>;
}

function ResearchColumn({ conversationId, turns, isLoading, onError, onActive, onRefresh }: { conversationId: string; turns: Turn[]; isLoading: boolean; onError: (error: ApiError) => void; onActive: (turnId: string, attemptId: string) => void; onRefresh: () => void }) {
  const selectedCitation = useWorkspaceStore((state) => state.selectedCitation);
  const activeTurnId = useWorkspaceStore((state) => state.activeTurnId);
  const events = useWorkspaceStore((state) => state.events);
  const [question, setQuestion] = useState("");
  const [isSubmitting, setIsSubmitting] = useState(false);
  const activeTurn = turns.find((turn) => turn.turnId === activeTurnId);
  const latest = turns.at(-1);
  const displayEvents = activeTurnId ? events : [];
  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    if (!question.trim() || isSubmitting) return;
    setIsSubmitting(true);
    try {
      const result = await api.submit(conversationId, question, commandId("submit"));
      setQuestion("");
      onActive(result.turnId, result.attemptId);
      onRefresh();
    } catch (cause) { onError(asApiError(cause)); }
    finally { setIsSubmitting(false); }
  };
  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && event.ctrlKey) { event.preventDefault(); void submit(); }
  };
  const canAsk = !activeTurn || !["running", "paused"].includes(activeTurn.status);
  return <div className="research-surface">
    <div className="research-toolbar"><div><span className="section-kicker"><History size={13} />研究记录</span><span className="turn-count mono">{turns.length.toString().padStart(2, "0")} TURNS</span></div><div className="toolbar-right">{turns.length > 1 && <TurnNavigator turns={turns} />}{latest && <span className={`state-label state-${latest.status}`}><span className="state-dot" />{STATUS_LABEL[latest.status]}</span>}</div></div>
    {isLoading ? <div className="loading-state"><LoaderCircle className="spin" size={22} /><span>正在读取研究记录</span></div> : turns.length === 0 ? <EmptyResearch /> : <ChapterStream turns={turns} onCitation={(citation) => useWorkspaceStore.getState().selectCitation(citation)} onError={onError} />}
    {displayEvents.length > 0 && activeTurn?.status === "running" && <ProgressStrip events={displayEvents} />}
    {selectedCitation && <div className="mobile-citation-context">检查器已打开：{selectedCitation.citationId}</div>}
    <form className="composer" onSubmit={(event) => void submit(event)}><div className="composer-label"><span>ASK THE WORKSPACE</span><span className="mono">{canAsk ? "READY" : "ACTIVE TURN"}</span></div><textarea aria-label="研究问题" disabled={!canAsk || isSubmitting} onChange={(event) => setQuestion(event.target.value)} onKeyDown={handleKeyDown} placeholder={canAsk ? "写下一个需要来源支持的问题…" : "当前研究完成后才能提交下一轮"} value={question} /><div className="composer-actions"><span className="composer-hint">{canAsk ? "Ctrl + Enter 提交" : "研究范围与当前轮次已冻结"}</span><button className="send-button" aria-label="提交研究问题" disabled={!canAsk || !question.trim() || isSubmitting} title="提交研究问题" type="submit">{isSubmitting ? <LoaderCircle className="spin" size={17} /> : <Send size={17} />}</button></div></form>
  </div>;
}

function ChapterStream({ turns, onCitation, onError }: { turns: Turn[]; onCitation: (citation: Citation) => void; onError: (error: ApiError) => void }) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const virtualizer = useVirtualizer({ count: turns.length, getScrollElement: () => scrollRef.current, estimateSize: () => 380, overscan: 4, getItemKey: (index) => turns[index]?.turnId ?? index });
  const items = virtualizer.getVirtualItems();
  return <div className="chapter-stream" ref={scrollRef}><div className="virtual-content" style={{ height: virtualizer.getTotalSize() }}>{items.map((item) => { const turn = turns[item.index]; return <div className="virtual-chapter" data-index={item.index} data-turn-id={turn.turnId} key={item.key} ref={virtualizer.measureElement} style={{ transform: `translateY(${item.start}px)` }}><TurnChapter turn={turn} onCitation={onCitation} onError={onError} /></div>; })}</div></div>;
}

function TurnNavigator({ turns }: { turns: Turn[] }) {
  const latestId = turns.at(-1)?.turnId ?? "";
  const [value, setValue] = useState(latestId);
  useEffect(() => setValue(latestId), [latestId]);
  const jump = (turnId: string) => {
    setValue(turnId);
    document.getElementById(turnId)?.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  return <label className="turn-navigator"><ArrowDown size={13} /><span className="sr-only">跳转到轮次</span><select aria-label="跳转到轮次" onChange={(event) => jump(event.target.value)} value={value}>{turns.map((turn) => <option key={turn.turnId} value={turn.turnId}>第 {turn.turnNumber} 轮</option>)}</select></label>;
}

function TurnChapter({ turn, onCitation, onError }: { turn: Turn; onCitation: (citation: Citation) => void; onError: (error: ApiError) => void }) {
  const queryCache = useQueryClient();
  const [rewriting, setRewriting] = useState(false);
  const [rewriteText, setRewriteText] = useState("");
  const userMessage = turn.messages.find((message) => message.role === "user");
  const answer = turn.messages.find((message) => message.role === "assistant");
  const attemptId = `attempt_${turn.turnId}_001`;
  const command = async (action: "pause" | "resume" | "retry") => {
    try { const result = await api.command(turn.turnId, attemptId, action, commandId(action)); if (result.turnId) useWorkspaceStore.getState().setActive(result.turnId, result.attemptId); await queryCache.invalidateQueries({ queryKey: ["turns"] }); }
    catch (cause) { onError(asApiError(cause)); }
  };
  const rewrite = async () => {
    if (!rewriteText.trim()) return;
    try { const result = await api.rewrite(turn.turnId, rewriteText, commandId("rewrite")); setRewriting(false); setRewriteText(""); useWorkspaceStore.getState().setActive(result.turnId, result.attemptId); await queryCache.invalidateQueries({ queryKey: ["turns"] }); }
    catch (cause) { onError(asApiError(cause)); }
  };
  return <article className={`turn-chapter turn-${turn.status}`} id={turn.turnId}>
    <div className="chapter-meta"><span className="chapter-number">{String(turn.turnNumber).padStart(2, "0")}</span><span className="mono">{turn.startedAt.slice(0, 10)}</span><span className={`status-chip status-chip-${turn.status}`}>{STATUS_LABEL[turn.status]}</span>{turn.retryOfTurnId && <span className="mono">RETRY</span>}<span className="chapter-rule" /></div>
    <h3>{userMessage?.content ?? "问题内容不可用"}</h3>
    {turn.progressEvents.length > 0 && <details className="progress-details"><summary><span><ChevronDown size={14} />研究过程</span><span className="mono">{turn.progressEvents.length} EVENTS</span></summary><ol>{turn.progressEvents.map((event, index) => <li key={`${turn.turnId}-${index}`}><span className={`event-marker marker-${event.kind}`} />{event.message}</li>)}</ol></details>}
    {answer ? <div className="answer-body"><ReactMarkdown remarkPlugins={[remarkGfm]}>{answer.content}</ReactMarkdown>{answer.citations.length > 0 && <div className="citation-row">{answer.citations.map((citation) => <CitationButton citation={citation} key={citation.citationId} onClick={() => onCitation(citation)} />)}</div>}</div> : turn.failure ? <div className="failure-block" role="alert"><ShieldAlert size={17} /><div><strong>{turn.failure.failureCode}</strong><p>{turn.failure.publicMessage}</p></div></div> : turn.status === "running" ? <div className="answer-placeholder"><LoaderCircle className="spin" size={18} /><span>正在整理来源并校验答案</span></div> : null}
    <div className="chapter-actions">{turn.status === "running" && <button className="text-button" onClick={() => void command("pause")} type="button"><Pause size={14} />暂停</button>}{turn.status === "paused" && <button className="text-button" onClick={() => void command("resume")} type="button"><Play size={14} />继续</button>}{["failed", "interrupted"].includes(turn.status) && turn.failure?.retryable && <button className="text-button" onClick={() => void command("retry")} type="button"><RotateCcw size={14} />新尝试</button>}{["paused", "failed", "interrupted", "completed"].includes(turn.status) && <button className="text-button" onClick={() => setRewriting((value) => !value)} type="button"><Pencil size={14} />重写</button>}</div>
    {rewriting && <div className="rewrite-row"><textarea aria-label="重写问题" onChange={(event) => setRewriteText(event.target.value)} placeholder="改写这一轮的问题" value={rewriteText} /><button className="primary-button" disabled={!rewriteText.trim()} onClick={() => void rewrite()} type="button"><Send size={14} />提交重写</button></div>}
  </article>;
}

function CitationButton({ citation, onClick }: { citation: Citation; onClick: () => void }) {
  const label = citation.sourceKind === "markdown_lines" ? `行 ${citation.startLine}-${citation.endLine}` : citation.physicalPage ? `页 ${citation.physicalPage}` : citation.sourceKind;
  return <button className={`citation-button citation-${citation.availability}`} aria-label={`${citation.citationId} ${citation.documentName} ${label}`} onClick={onClick} title={`${citation.documentName} · ${label} · ${citation.availability}`} type="button"><span>[{citation.citationId.replace("cite_", "")}]</span>{label}</button>;
}

function ProgressStrip({ events }: { events: WorkspaceEvent[] }) { const progress = progressFromEvents(events); return <div className="progress-strip" aria-live="polite"><LoaderCircle className="spin" size={16} /><div><span>{progress.at(-1)?.message ?? "研究进行中"}</span><small className="mono">{events.at(-1)?.event?.toUpperCase()} · {events.at(-1)?.seq?.toString().padStart(3, "0")}</small></div></div>; }

function InspectorPanel({ activeTurnId, onError }: { activeTurnId: string | null; onError: (error: ApiError) => void }) {
  const mode = useWorkspaceStore((state) => state.inspectorMode);
  const citation = useWorkspaceStore((state) => state.selectedCitation);
  const setMode = useWorkspaceStore((state) => state.setInspectorMode);
  const trace = useQuery({ queryKey: ["trace", activeTurnId], queryFn: () => api.trace(activeTurnId!), enabled: Boolean(activeTurnId && mode === "trace") });
  const preview = useQuery({ queryKey: ["preview", citation?.citationId], queryFn: () => api.preview(citation!.citationId), enabled: Boolean(citation && mode === "evidence") });
  const exportTrace = async () => { if (!activeTurnId) return; try { await api.exportTrace(activeTurnId); } catch (cause) { onError(asApiError(cause)); } };
  return <div className="inspector-panel"><div className="inspector-header"><div><p className="eyebrow">INSPECTOR</p><h2>{citation ? citation.citationId : "检查器"}</h2></div><button className="icon-button subtle" aria-label="关闭检查器" title="关闭检查器" onClick={() => useWorkspaceStore.getState().selectCitation(null)} type="button"><X size={16} /></button></div><div className="segmented-control" role="tablist"><button className={mode === "evidence" ? "is-active" : ""} onClick={() => setMode("evidence")} role="tab" type="button"><BookOpen size={14} />证据</button><button className={mode === "trace" ? "is-active" : ""} onClick={() => setMode("trace")} role="tab" type="button"><History size={14} />Trace</button></div>{mode === "evidence" ? <EvidencePreview citation={citation} data={preview.data} isLoading={preview.isLoading} error={preview.error} /> : <TracePreview activeTurnId={activeTurnId} data={trace.data} isLoading={trace.isLoading} onExport={() => void exportTrace()} />}</div>;
}

function EvidencePreview({ citation, data, isLoading, error }: { citation: Citation | null; data?: Record<string, unknown>; isLoading: boolean; error: Error | null }) {
  if (!citation) return <div className="inspector-empty"><BookOpen size={25} /><strong>选择一个引用</strong><span>答案中的脚注会在这里打开来源检查。</span></div>;
  if (["stale", "deleted", "unknown"].includes(citation.availability)) return <div className="inspector-empty"><ShieldAlert size={25} /><strong>{citation.availability === "stale" ? "来源已过期" : citation.availability === "deleted" ? "来源已删除" : "来源不可用"}</strong><span>{citation.documentName}<br /><span className="mono">{citation.documentRevision.slice(0, 20)}…</span></span></div>;
  if (isLoading) return <div className="loading-state compact"><LoaderCircle className="spin" size={20} /><span>正在加载证据</span></div>;
  if (error) return <div className="failure-block compact"><CircleAlert size={17} /><div><strong>evidence_unavailable</strong><p>来源加载失败，请稍后重试。</p></div></div>;
  const source = data?.source as Record<string, unknown> | undefined;
  return <div className="evidence-content"><div className="source-heading"><FileText size={16} /><div><strong>{citation.documentName}</strong><span>{citation.sourceKind === "markdown_lines" ? `第 ${citation.startLine}-${citation.endLine} 行` : `第 ${citation.physicalPage ?? "?"} 页`}</span></div></div><div className="revision-line"><span className="status-dot success" />CURRENT REVISION <span className="mono">{citation.documentRevision.slice(0, 18)}…</span></div><pre className="source-preview">{typeof source?.text === "string" ? source.text : JSON.stringify(source ?? {}, null, 2)}</pre></div>;
}

function TracePreview({ activeTurnId, data, isLoading, onExport }: { activeTurnId: string | null; data?: { items: WorkspaceEvent[]; redacted: boolean }; isLoading: boolean; onExport: () => void }) {
  const [filter, setFilter] = useState("all");
  const items = useMemo(() => filter === "all" ? data?.items ?? [] : (data?.items ?? []).filter((item) => item.event === filter), [data?.items, filter]);
  if (!activeTurnId) return <div className="inspector-empty"><History size={25} /><strong>没有活动轮次</strong><span>完成研究后可以查看公开执行轨迹。</span></div>;
  if (isLoading) return <div className="loading-state compact"><LoaderCircle className="spin" size={20} /><span>正在读取 Trace</span></div>;
  return <div className="trace-content"><div className="trace-toolbar"><span className="mono">{items.length} EVENTS</span><div className="trace-actions"><select aria-label="过滤 Trace" onChange={(event) => setFilter(event.target.value)} value={filter}><option value="all">全部</option><option value="phase">Phase</option><option value="action">Action</option><option value="evidence">Evidence</option><option value="error">Error</option></select><button className="text-button" onClick={onExport} type="button"><Archive size={14} />导出</button></div></div>{items.map((item) => <div className="trace-item" key={item.id}><span className={`event-marker marker-${item.event}`} /><div><strong>{item.event}</strong><p>{typeof item.data.message === "string" ? item.data.message : item.data.status ?? "公开状态事件"}</p></div><span className="mono">{String(item.seq).padStart(3, "0")}</span></div>)}</div>;
}

function DocumentsPanel({ documents, onUpload, onDelete, onDeleteMany }: { documents: Document[]; onUpload: (file: File) => Promise<void>; onDelete: (id: string) => Promise<void>; onDeleteMany: (ids: string[]) => Promise<void> }) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [deleteSelection, setDeleteSelection] = useState<string[]>([]);
  const [deletingIds, setDeletingIds] = useState<string[]>([]);
  const [uploadingName, setUploadingName] = useState<string | null>(null);
  const allSelected = documents.length > 0 && deleteSelection.length === documents.length;
  const isDeleting = deletingIds.length > 0;
  const isUploading = uploadingName !== null;
  const isBusy = isDeleting || isUploading;
  useEffect(() => {
    const available = new Set(documents.map((document) => document.docId));
    setDeleteSelection((items) => items.filter((id) => available.has(id)));
  }, [documents]);
  const toggleDeleteSelection = (id: string) => {
    setDeleteSelection((items) => items.includes(id) ? items.filter((item) => item !== id) : [...items, id]);
  };
  const uploadDocument = async (file: File) => {
    setUploadingName(file.name);
    try {
      await onUpload(file);
    } catch {
      // The parent already surfaced the API error in the workspace banner.
    } finally {
      setUploadingName(null);
    }
  };
  const deleteOne = async (document: Document) => {
    if (!window.confirm(`确认删除文档“${document.name}”？`)) return;
    setDeletingIds([document.docId]);
    try {
      await onDelete(document.docId);
      setDeleteSelection((items) => items.filter((id) => id !== document.docId));
      setDeletingIds([]);
    } catch {
      // The parent already surfaced the API error in the workspace banner.
      setDeletingIds([]);
    }
  };
  const deleteSelected = async () => {
    if (!deleteSelection.length || !window.confirm(`确认删除已选的 ${deleteSelection.length} 份文档？`)) return;
    const ids = [...deleteSelection];
    setDeletingIds(ids);
    try {
      await onDeleteMany(ids);
      setDeleteSelection([]);
      setDeletingIds([]);
    } catch {
      // Keep the selection so the user can retry after resolving the error.
      setDeletingIds([]);
    }
  };
  const busyMessage = isDeleting ? <><LoaderCircle className="spin" size={13} />正在删除 {deletingIds.length} 份文档</> : <><LoaderCircle className="spin" size={13} />正在上传 {uploadingName}</>;
  return <section className="documents-panel"><div className="rail-section-header"><span>文档与来源</span>{isBusy ? <span className={isDeleting ? "document-delete-progress" : "document-upload-progress"} role="status" aria-live="polite">{busyMessage}</span> : <><button className="icon-button subtle" aria-label={allSelected ? "取消全选删除" : "全选文档"} title={allSelected ? "取消全选" : "全选文档"} onClick={() => setDeleteSelection(allSelected ? [] : documents.map((document) => document.docId))} type="button"><Check size={14} /></button>{deleteSelection.length > 0 && <button className="icon-button subtle danger-icon" aria-label={`删除已选 ${deleteSelection.length} 份文档`} title={`删除已选 ${deleteSelection.length} 份文档`} onClick={() => void deleteSelected()} type="button"><Trash2 size={14} /></button>}<button className="icon-button subtle" aria-label="上传文档" title="上传文档" onClick={() => inputRef.current?.click()} type="button"><FilePlus2 size={15} /></button></>}</div><input ref={inputRef} hidden accept=".md,.markdown,.pdf" onChange={(event) => { const file = event.target.files?.[0]; if (file) void uploadDocument(file); event.target.value = ""; }} type="file" />{documents.length === 0 ? <div className="doc-empty"><FolderOpen size={20} /><span>还没有文档</span><button className="text-button" onClick={() => inputRef.current?.click()} type="button"><Plus size={14} />上传第一份</button></div> : <div className="document-list" aria-busy={isBusy}>{documents.map((document) => { const isDocumentDeleting = deletingIds.includes(document.docId); return <div className={`document-row ${deleteSelection.includes(document.docId) ? "is-delete-selected" : ""} ${isDocumentDeleting ? "is-deleting" : ""}`} key={document.docId}><span className="file-icon">{document.type === "pdf" ? "PDF" : "MD"}</span><span className="document-name">{document.name}<small>{document.type === "pdf" ? `${document.pageCount ?? "?"} 页` : `${document.lineCount ?? "?"} 行`}</small></span>{isDocumentDeleting ? <span className="document-delete-status" role="status"><LoaderCircle className="spin" size={13} />删除中</span> : <><input className="delete-selection-box" aria-label={`选择删除 ${document.name}`} checked={deleteSelection.includes(document.docId)} disabled={isBusy} onChange={() => toggleDeleteSelection(document.docId)} type="checkbox" /><button className="icon-button subtle danger-icon" aria-label={`删除 ${document.name}`} disabled={isBusy} title="删除文档" onClick={() => void deleteOne(document)} type="button"><Trash2 size={13} /></button></>}</div>; })}</div>}</section>;
}

function EmptyWorkspace({ onCreate }: { onCreate: () => void }) { return <div className="empty-workspace"><div className="empty-glyph"><Sparkles size={27} /></div><p className="eyebrow">LOCAL RESEARCH DESK</p><h2>从一个问题开始</h2><p>创建会话，加入一份文档，然后把需要来源支持的问题交给研究工作台。</p><button className="primary-button" onClick={onCreate} type="button"><Plus size={16} />新建会话</button></div>; }
function EmptyResearch() { return <div className="empty-research"><div className="empty-glyph small"><BookOpen size={21} /></div><h3>这段会话还没有研究记录</h3><p>先从左侧选择文档范围，再在底部提交问题。</p></div>; }
function StatusScreen({ label, detail, danger = false }: { label: string; detail?: string; danger?: boolean }) { const Icon = danger ? ShieldAlert : LoaderCircle; return <div className={`status-screen ${danger ? "is-danger" : ""}`}><div className="empty-glyph"><Icon className={!danger ? "spin" : ""} size={25} /></div><h1>{label}</h1>{detail && <p>{detail}</p>}</div>; }

function asApiError(cause: unknown): ApiError { return cause instanceof ApiError ? cause : new ApiError({ code: "internal_error", message: cause instanceof Error ? cause.message : "工作区请求失败。" }); }

export default App;

createRoot(document.getElementById("root")!).render(<App />);
