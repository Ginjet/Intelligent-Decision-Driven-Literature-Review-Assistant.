import { QueryClient, QueryClientProvider, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import {
  Archive,
  ArrowDown,
  BookOpen,
  Check,
  ChevronDown,
  CircleAlert,
  Cpu,
  Eye,
  EyeOff,
  FilePlus2,
  FileText,
  FolderOpen,
  GripVertical,
  History,
  LoaderCircle,
  MapPin,
  Menu,
  MoreHorizontal,
  Pencil,
  Play,
  Plus,
  Send,
  Settings2,
  Square,
  ShieldAlert,
  Sparkles,
  Target,
  Trash2,
  X,
} from "lucide-react";
import { FormEvent, KeyboardEvent, useEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, useSearchParams } from "react-router-dom";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { api, ApiError, commandId, type Citation, type Conversation, type Document, type ExecutionPublicStatus, type Message, type ModelProfile, type ProgressEvent, type ResearchLocator, type Turn, type WorkspaceEvent } from "./lib/api";
import { connectResearchStream } from "./lib/sse";
import { progressEventFromWorkspaceEvent, progressFromEvents, useWorkspaceStore } from "./state/workspaceStore";
import "./styles.css";

const queryClient = new QueryClient({ defaultOptions: { queries: { staleTime: 5_000, retry: 1 } } });

const STATUS_LABEL: Record<Turn["status"], string> = {
  running: "研究中",
  paused: "已停止",
  completed: "已完成",
  failed: "需要重试",
  interrupted: "已中断",
};

const EXECUTION_STATUS_LABEL: Record<ExecutionPublicStatus, string> = {
  running: "研究中",
  paused: "已停止",
  recoverable_error: "可从断点恢复",
  unrecoverable_error: "无法恢复",
  completed: "已完成",
};

const DEFAULT_INSPECTOR_WIDTH = 322;
const MIN_INSPECTOR_WIDTH = 280;
const MAX_INSPECTOR_WIDTH = 960;
const INSPECTOR_RESIZE_HANDLE_WIDTH = 12;
const MIN_RESEARCH_WIDTH = 520;
const INSPECTOR_WIDTH_STORAGE_KEY = "pageindex.inspector-width";

function maxInspectorWidth(viewportWidth = typeof window === "undefined" ? 1440 : window.innerWidth): number {
  const sessionsWidth = viewportWidth <= 1120 ? 240 : 272;
  return Math.max(
    MIN_INSPECTOR_WIDTH,
    Math.min(MAX_INSPECTOR_WIDTH, viewportWidth - sessionsWidth - MIN_RESEARCH_WIDTH - INSPECTOR_RESIZE_HANDLE_WIDTH),
  );
}

function clampInspectorWidth(value: number): number {
  return Math.min(maxInspectorWidth(), Math.max(MIN_INSPECTOR_WIDTH, value));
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
  const inspectorMaxWidth = maxInspectorWidth();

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
    const active = turns.data?.items.findLast((turn) => turn.execution.publicStatus === "running");
    if (active?.execution.attemptId && (activeTurnId !== active.turnId || activeAttemptId !== active.execution.attemptId)) {
      setActive(active.turnId, active.execution.attemptId);
      return;
    }
    if (
      activeTurnId &&
      turns.data?.items.some(
        (turn) => turn.turnId === activeTurnId && turn.execution.publicStatus !== "running",
      )
    ) {
      setActive(null, null);
    }
  }, [activeAttemptId, activeTurnId, setActive, turns.data?.items]);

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
    const clampForViewport = () => setInspectorWidth((value) => clampInspectorWidth(value));
    window.addEventListener("resize", clampForViewport);
    return () => window.removeEventListener("resize", clampForViewport);
  }, []);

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
            aria-valuemax={inspectorMaxWidth}
            aria-valuenow={inspectorWidth}
            title="拖动调整检查器宽度"
            tabIndex={0}
            onPointerDown={beginInspectorResize}
            onKeyDown={(event: KeyboardEvent<HTMLDivElement>) => {
              let nextWidth: number | null = null;
              if (event.key === "ArrowLeft") nextWidth = inspectorWidth + 16;
              if (event.key === "ArrowRight") nextWidth = inspectorWidth - 16;
              if (event.key === "Home") nextWidth = MIN_INSPECTOR_WIDTH;
              if (event.key === "End") nextWidth = inspectorMaxWidth;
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
    <div className="workspace-controls">
      <ModelSwitcher onError={onError} />
      {conversation && <div className="scope-control"><button className={`scope-button ${scope.length ? "has-scope" : ""}`} onClick={() => setShowDocs((value) => !value)} type="button"><BookOpen size={15} /><span>{scope.length ? `${scope.length} 个文档已纳入范围` : "选择研究范围"}</span><ChevronDown size={14} /></button>{showDocs && <div className="scope-menu" role="menu">{documents.length === 0 ? <div className="menu-empty">上传文档后在这里选择</div> : documents.map((document) => <label className="scope-option" key={document.docId}><input checked={scope.includes(document.docId)} onChange={() => void toggleDocument(document.docId)} type="checkbox" /><FileText size={15} /><span>{document.name}</span><small>{document.type.toUpperCase()}</small></label>)}</div>}</div>}
    </div>
  </header>;
}

function ModelSwitcher({ onError }: { onError: (error: ApiError) => void }) {
  const queryCache = useQueryClient();
  const [isOpen, setIsOpen] = useState(false);
  const models = useQuery({ queryKey: ["models"], queryFn: api.models });
  const selectModel = useMutation({
    mutationFn: api.selectModel,
    onSuccess: (selection) => {
      queryCache.setQueryData(["models"], selection);
      setIsOpen(false);
    },
    onError: (cause) => onError(asApiError(cause)),
  });
  const selected = models.data?.items.find((item) => item.profileId === models.data?.selectedProfileId) ?? null;
  const providers = useMemo(() => {
    const values = new Map<string, ModelProfile[]>();
    for (const item of models.data?.items ?? []) {
      const group = item.provider === "deepseek" ? "DeepSeek" : "GPT 5.6";
      values.set(group, [...(values.get(group) ?? []), item]);
    }
    return [...values.entries()];
  }, [models.data?.items]);
  const isPending = Boolean(models.data?.pendingProfileId);
  return <div className="model-control">
    <button
      aria-expanded={isOpen}
      aria-haspopup="listbox"
      className={`model-button${isPending ? " has-pending" : ""}`}
      disabled={models.isLoading || models.isError}
      onClick={() => setIsOpen((value) => !value)}
      type="button"
    >
      {selectModel.isPending ? <LoaderCircle className="spin" size={15} /> : <Settings2 size={15} />}
      <span className="model-button-copy">
        <strong>{selected?.displayName ?? (models.isLoading ? "正在读取模型" : "模型不可用")}</strong>
        <small>{isPending ? "下一轮生效" : "当前模型"}</small>
      </span>
      {selected && <span className={`model-vision ${selected.capabilities.vision ? "is-enabled" : ""}`} title={selected.capabilities.vision ? "支持视觉研究" : "仅文本研究"}>{selected.capabilities.vision ? <Eye size={13} /> : <EyeOff size={13} />}</span>}
      <ChevronDown size={14} />
    </button>
    {isOpen && <div className="model-menu" role="listbox" aria-label="选择下一轮研究模型">
      {providers.map(([provider, items]) => <section className="model-provider" key={provider}>
        <div className="model-provider-heading"><span>{provider}</span><span className="mono">{items.length}</span></div>
        {items.map((item) => {
          const isSelected = item.profileId === models.data?.selectedProfileId;
          const disabled = item.credentialStatus !== "configured" || selectModel.isPending;
          return <button
            aria-selected={isSelected}
            className={`model-option${isSelected ? " is-selected" : ""}`}
            disabled={disabled}
            key={item.profileId}
            onClick={() => selectModel.mutate(item.profileId)}
            role="option"
            type="button"
          >
            <span className="model-option-icon"><Cpu size={15} /></span>
            <span className="model-option-copy"><strong>{item.displayName}</strong><small>{item.capabilities.vision ? "文本 / 视觉" : "仅文本"}</small></span>
            <span className={`model-option-capability ${item.capabilities.vision ? "is-vision" : ""}`}>{item.capabilities.vision ? <Eye size={13} /> : <EyeOff size={13} />}</span>
            {isSelected && <Check size={15} />}
          </button>;
        })}
      </section>)}
      <div className="model-menu-status" aria-live="polite">{isPending ? "已选择，将在下一轮研究生效" : "模型在每轮研究开始时锁定"}</div>
    </div>}
  </div>;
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
  const isLiveTurn = Boolean(activeTurnId && (!activeTurn || activeTurn.execution.publicStatus === "running"));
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
  const canAsk = activeTurnId === null || Boolean(
    activeTurn && activeTurn.execution.publicStatus !== "running",
  );
  return <div className="research-surface">
    <div className="research-toolbar"><div><span className="section-kicker"><History size={13} />研究记录</span><span className="turn-count mono">{turns.length.toString().padStart(2, "0")} TURNS</span></div><div className="toolbar-right">{turns.length > 1 && <TurnNavigator turns={turns} />}{latest && <span className={`state-label state-${latest.execution.publicStatus}`}><span className="state-dot" />{EXECUTION_STATUS_LABEL[latest.execution.publicStatus]}</span>}</div></div>
    {isLoading ? <div className="loading-state"><LoaderCircle className="spin" size={22} /><span>正在读取研究记录</span></div> : turns.length === 0 ? <EmptyResearch /> : <ChapterStream conversationId={conversationId} turns={turns} liveEvents={isLiveTurn ? displayEvents : []} liveTurnId={isLiveTurn ? activeTurnId : null} onCitation={(citation) => useWorkspaceStore.getState().selectCitation(citation)} onError={onError} />}
    {selectedCitation && <div className="mobile-citation-context">检查器已打开：{selectedCitation.citationId}</div>}
    <form className="composer" onSubmit={(event) => void submit(event)}><div className="composer-label"><span>ASK THE WORKSPACE</span><span className="mono">{canAsk ? "READY" : "ACTIVE TURN"}</span></div><textarea aria-label="研究问题" disabled={!canAsk || isSubmitting} onChange={(event) => setQuestion(event.target.value)} onKeyDown={handleKeyDown} placeholder={canAsk ? "写下一个需要来源支持的问题…" : "当前研究完成后才能提交下一轮"} value={question} /><div className="composer-actions"><span className="composer-hint">{canAsk ? "Ctrl + Enter 提交" : "研究范围与当前轮次已冻结"}</span><button className="send-button" aria-label="提交研究问题" disabled={!canAsk || !question.trim() || isSubmitting} title="提交研究问题" type="submit">{isSubmitting ? <LoaderCircle className="spin" size={17} /> : <Send size={17} />}</button></div></form>
  </div>;
}

function ChapterStream({ conversationId, turns, liveEvents, liveTurnId, onCitation, onError }: { conversationId: string; turns: Turn[]; liveEvents: WorkspaceEvent[]; liveTurnId: string | null; onCitation: (citation: Citation) => void; onError: (error: ApiError) => void }) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const positionedConversation = useRef<string | null>(null);
  const virtualizer = useVirtualizer({ count: turns.length, getScrollElement: () => scrollRef.current, estimateSize: () => 380, overscan: 4, getItemKey: (index) => turns[index]?.turnId ?? index });
  const items = virtualizer.getVirtualItems();
  useEffect(() => {
    const hasCurrentTurns = turns.length > 0 && turns.every((turn) => turn.conversationId === conversationId);
    if (!hasCurrentTurns || positionedConversation.current === conversationId) return;
    let secondFrame: number | null = null;
    const firstFrame = requestAnimationFrame(() => {
      positionedConversation.current = conversationId;
      virtualizer.scrollToIndex(turns.length - 1, { align: "end" });
      secondFrame = requestAnimationFrame(() => virtualizer.scrollToIndex(turns.length - 1, { align: "end" }));
    });
    return () => {
      cancelAnimationFrame(firstFrame);
      if (secondFrame !== null) cancelAnimationFrame(secondFrame);
    };
  }, [conversationId, turns, virtualizer]);
  return <div className="chapter-stream" ref={scrollRef}><div className="virtual-content" style={{ height: virtualizer.getTotalSize() }}>{items.map((item) => { const turn = turns[item.index]; return <div className="virtual-chapter" data-index={item.index} data-turn-id={turn.turnId} key={item.key} ref={virtualizer.measureElement} style={{ transform: `translateY(${item.start}px)` }}><TurnChapter turn={turn} liveEvents={turn.turnId === liveTurnId ? liveEvents : []} liveTurnId={liveTurnId} onCitation={onCitation} onError={onError} /></div>; })}</div></div>;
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

function TurnChapter({ turn, liveEvents, liveTurnId, onCitation, onError }: { turn: Turn; liveEvents: WorkspaceEvent[]; liveTurnId: string | null; onCitation: (citation: Citation) => void; onError: (error: ApiError) => void }) {
  const queryCache = useQueryClient();
  const userMessage = turn.messages.find((message) => message.role === "user");
  const answer = turn.messages.find((message) => message.role === "assistant");
  const [rewriting, setRewriting] = useState(false);
  const [rewriteText, setRewriteText] = useState("");
  const [pendingAction, setPendingAction] = useState<"pause" | "resume" | null>(null);
  const [researchOpen, setResearchOpen] = useState(() => !answer);
  const execution = turn.execution;
  const isLiveChapter = turn.turnId === liveTurnId && execution.publicStatus === "running";
  useEffect(() => {
    if (answer) setResearchOpen(false);
  }, [answer?.messageId]);
  const command = async (action: "pause" | "resume") => {
    if (!execution.attemptId || pendingAction) return;
    setPendingAction(action);
    try {
      const result = await api.command(turn.turnId, execution.attemptId, action, commandId(action));
      if (result.turnId && result.attemptId) useWorkspaceStore.getState().setActive(result.turnId, result.attemptId);
      await queryCache.invalidateQueries({ queryKey: ["turns"] });
    }
    catch (cause) { onError(asApiError(cause)); }
    finally { setPendingAction(null); }
  };
  const rewrite = async () => {
    if (!rewriteText.trim()) return;
    try { const result = await api.rewrite(turn.turnId, rewriteText, commandId("rewrite")); setRewriting(false); setRewriteText(""); useWorkspaceStore.getState().setActive(result.turnId, result.attemptId); await queryCache.invalidateQueries({ queryKey: ["turns"] }); }
    catch (cause) { onError(asApiError(cause)); }
  };
  const action = execution.primaryAction;
  const actionLabel = action === "pause"
    ? pendingAction === "pause" ? "正在停止" : "停止"
    : action === "continue"
      ? pendingAction === "resume" ? "正在继续" : "继续"
      : pendingAction === "resume" ? "正在恢复" : "从断点处恢复";
  const actionIcon = pendingAction ? <LoaderCircle className="spin" size={14} /> : action === "pause" ? <Square size={14} /> : <Play size={14} />;
  const failure = turn.failure ?? (execution.errorCode ? { failureCode: execution.errorCode, publicMessage: execution.errorMessage ?? "研究未能继续。", retryable: false, terminalAttempts: [] } : null);
  const researchEvents = completedResearchEvents(turn, answer, failure);
  return <article className={`turn-chapter turn-${execution.publicStatus}`} id={turn.turnId}>
    <div className="chapter-meta"><span className="chapter-number">{String(turn.turnNumber).padStart(2, "0")}</span><span className="mono">{turn.startedAt.slice(0, 10)}</span><span className={`status-chip status-chip-${execution.publicStatus}`}>{EXECUTION_STATUS_LABEL[execution.publicStatus]}</span>{execution.attemptNumber && <span className="mono">ATTEMPT {String(execution.attemptNumber).padStart(3, "0")}</span>}<span className="chapter-rule" /></div>
    <h3>{userMessage?.content ?? "问题内容不可用"}</h3>
    {!isLiveChapter && researchEvents.length > 0 && <details className="progress-details" onToggle={(event) => setResearchOpen(event.currentTarget.open)} open={researchOpen}><summary><span><ChevronDown size={14} />研究过程</span><span className="mono">{researchEvents.length} STEPS</span></summary><div className="activity-timeline">{researchEvents.map((event, index) => <ProgressActivity event={event} key={`${turn.turnId}-${index}`} sequence={index + 1} compact />)}</div></details>}
    {answer ? <AnswerBody answer={answer} onCitation={onCitation} /> : failure ? <div className="failure-block" role="alert"><ShieldAlert size={17} /><div><strong>{failure.failureCode}</strong><p>{failure.publicMessage}</p>{failure.terminalAttempts.length > 0 && <TerminalAttempts attempts={failure.terminalAttempts} />}</div></div> : isLiveChapter ? <ProgressStrip events={liveEvents} /> : null}
    <div className="chapter-actions">{action && <button className="text-button" disabled={Boolean(pendingAction)} onClick={() => void command(action === "pause" ? "pause" : "resume")} type="button">{actionIcon}{actionLabel}</button>}{execution.publicStatus !== "running" && <button className="text-button" disabled={Boolean(pendingAction)} onClick={() => setRewriting((value) => !value)} type="button"><Pencil size={14} />重写</button>}</div>
    {rewriting && <div className="rewrite-row"><textarea aria-label="重写问题" onChange={(event) => setRewriteText(event.target.value)} placeholder="改写这一轮的问题" value={rewriteText} /><button className="primary-button" disabled={!rewriteText.trim()} onClick={() => void rewrite()} type="button"><Send size={14} />提交重写</button></div>}
  </article>;
}

function completedResearchEvents(
  turn: Turn,
  answer: Message | undefined,
  failure: Turn["failure"],
): ProgressEvent[] {
  const events = [...turn.progressEvents];
  if (answer && !events.some((event) => event.kind === "answer")) {
    events.push({ kind: "answer", message: "已生成最终回答" });
  }
  if (turn.execution.publicStatus === "completed" && !events.some((event) => event.kind === "complete")) {
    events.push({ kind: "complete", message: "研究已完成" });
  } else if (turn.execution.publicStatus === "paused" && !events.some((event) => event.kind === "paused")) {
    events.push({ kind: "paused", message: "研究已停止" });
  } else if (
    failure
    && ["recoverable_error", "unrecoverable_error"].includes(turn.execution.publicStatus)
    && !events.some((event) => event.kind === "error" && event.errorCode === failure.failureCode)
  ) {
    events.push({
      kind: "error",
      message: failure.publicMessage,
      errorCode: failure.failureCode,
      retryable: failure.retryable,
    });
  }
  return events;
}

const ANSWER_SOURCE_LABEL = {
  current_evidence: "本轮资料",
  history_evidence: "历史资料",
  history_recall: "历史对话回顾",
  model_judgment: "一般判断，未由资料验证",
} as const;

function AnswerBody({ answer, onCitation }: { answer: Message; onCitation: (citation: Citation) => void }) {
  if (answer.answerBlocks.length === 0) {
    return <div className="answer-body"><ReactMarkdown remarkPlugins={[remarkGfm]}>{answer.content}</ReactMarkdown>{answer.citations.length > 0 && <div className="citation-row">{answer.citations.map((citation) => <CitationButton citation={citation} key={citation.citationId} onClick={() => onCitation(citation)} />)}</div>}</div>;
  }
  const citations = new Map(answer.citations.map((citation) => [citation.citationId, citation]));
  return <div className="answer-body">{answer.answerBlocks.map((block, index) => {
    const blockCitations = block.citationIds.map((citationId) => citations.get(citationId)).filter((citation): citation is Citation => Boolean(citation));
    return <section className={`answer-block answer-source-${block.source}`} key={`${block.source}-${index}`}><span className="answer-provenance">{ANSWER_SOURCE_LABEL[block.source]}</span><ReactMarkdown remarkPlugins={[remarkGfm]}>{block.text}</ReactMarkdown>{blockCitations.length > 0 && <div className="citation-row">{blockCitations.map((citation) => <CitationButton citation={citation} key={citation.citationId} onClick={() => onCitation(citation)} />)}</div>}</section>;
  })}</div>;
}

function TerminalAttempts({ attempts }: { attempts: Array<{ attempt: number; issues: Array<{ code: string; stage: string; path: Array<string | number>; message: string; itemIds: string[]; evidenceIds: string[] }> }> }) {
  return <div className="terminal-attempts"><p className="terminal-attempts-title">终态提交记录</p>{attempts.map((attempt) => <details key={attempt.attempt} open><summary>Attempt {String(attempt.attempt).padStart(3, "0")} · {attempt.issues.length} issues</summary><ul>{attempt.issues.map((issue, index) => <li key={`${attempt.attempt}-${index}`}><strong>{issue.code}</strong><span>{issue.stage} · {issue.path.length ? issue.path.join(".") : "root"}</span><p>{issue.message}</p>{(issue.itemIds.length > 0 || issue.evidenceIds.length > 0) && <small>{[...issue.itemIds, ...issue.evidenceIds].join(", ")}</small>}</li>)}</ul></details>)}</div>;
}

function CitationButton({ citation, onClick }: { citation: Citation; onClick: () => void }) {
  const label = citation.sourceKind === "markdown_lines" ? `行 ${citation.startLine}-${citation.endLine}` : citation.physicalPage ? `页 ${citation.physicalPage}` : citation.sourceKind;
  const provenance = citation.provenance === "history_turn" ? "历史资料" : "本轮资料";
  return <button className={`citation-button citation-${citation.availability} citation-${citation.provenance}`} aria-label={`${provenance} ${citation.citationId} ${citation.documentName} ${label}`} onClick={onClick} title={`${provenance} · ${citation.documentName} · ${label} · ${citation.availability}`} type="button"><span>[{citation.citationId.replace("cite_", "")}]</span>{label}</button>;
}

const EVENT_LABEL: Record<string, string> = {
  phase: "规划",
  action: "执行动作",
  evidence: "获得证据",
  checkpoint: "定位进展",
  output: "整理结果",
  answer: "最终回答",
  complete: "完成",
  error: "需要调整",
  paused: "已停止",
};

const TOOL_LABEL: Record<string, string> = {
  search: "检索",
  continue_result: "展开检索",
  inspect: "结构定位",
  read_text: "读取原文",
  locate_page: "定位页面",
  view_page: "查看页面",
  view_asset: "查看图表",
  manage_research_ledger: "更新研究清单",
  record_visual_findings: "记录视觉发现",
};

function formatLocator(locator?: ResearchLocator): string[] {
  if (!locator) return [];
  const facts: string[] = [];
  const document = locator.documents?.[0];
  if (document) facts.push(document);
  const pages = locator.pages?.filter((page) => Number.isInteger(page) && page > 0) ?? [];
  if (pages.length) facts.push(pages.length === 1 ? `第 ${pages[0]} 页` : `第 ${pages.slice(0, 3).join("、")} 页`);
  const lineRange = locator.lineRanges?.[0];
  if (lineRange && lineRange.start > 0 && lineRange.end >= lineRange.start) facts.push(`第 ${lineRange.start}-${lineRange.end} 行`);
  return facts;
}

function activityFacts(event: ProgressEvent): string[] {
  const facts = formatLocator(event.locator);
  const effect = event.effect ?? {};
  const newNavigation = typeof effect.new_navigation === "number" ? effect.new_navigation : 0;
  const newHandles = typeof effect.new_actionable_handles === "number" ? effect.new_actionable_handles : 0;
  if ((event.observationCount ?? 0) > 0) facts.push(`${event.observationCount} 条可引用证据`);
  else if (newNavigation > 0 || newHandles > 0) facts.push(`${newNavigation || newHandles} 个新定位`);
  const noProgress = event.budget?.no_progress_streak;
  if (typeof noProgress === "number" && noProgress > 0) facts.push(`无进展 ${noProgress} 次`);
  return facts;
}

function ProgressActivity({ event, compact = false, active = false, sequence }: { event: ProgressEvent; compact?: boolean; active?: boolean; sequence?: number }) {
  const facts = activityFacts(event);
  const hasObjectiveInMessage = Boolean(event.objective && event.message.includes(event.objective));
  return <div className={`research-activity ${compact ? "is-compact" : ""} ${active ? "is-active" : ""}`}>
    <span className={`event-marker marker-${event.kind}`} />
    <div className="activity-body">
      <div className="activity-heading"><strong>{event.message}</strong><span className="activity-kind">{EVENT_LABEL[event.kind] ?? event.kind}</span></div>
      {event.objective && !hasObjectiveInMessage && <p className="activity-objective">目的：{event.objective}</p>}
      {(event.toolName || facts.length > 0 || event.errorCode) && <div className="activity-facts">
        {event.toolName && <span className="activity-fact activity-tool">{TOOL_LABEL[event.toolName] ?? event.toolName}</span>}
        {facts.map((fact) => <span className="activity-fact" key={fact}><MapPin size={11} />{fact}</span>)}
        {event.errorCode && <span className="activity-fact activity-error">{event.errorCode}</span>}
      </div>}
    </div>
    {sequence !== undefined && <span className="mono activity-sequence">{String(sequence).padStart(2, "0")}</span>}
  </div>;
}

function ProgressStrip({ events }: { events: WorkspaceEvent[] }) {
  const progress = progressFromEvents(events);
  const current = progress.at(-1);
  if (!current) return null;
  const previous = progress.slice(-4, -1).reverse();
  return <section className="progress-strip" aria-live="polite" aria-label="当前研究活动">
    <div className="progress-header"><span className="section-kicker"><Target size={13} />当前研究动作</span><span className="mono progress-count">{progress.length} STEPS · {events.at(-1)?.seq?.toString().padStart(3, "0")}</span></div>
    <ProgressActivity event={current} active />
    {previous.length > 0 && <div className="recent-activities">{previous.map((event, index) => <ProgressActivity event={event} key={`${event.kind}-${index}`} compact />)}</div>}
  </section>;
}

function InspectorPanel({ activeTurnId, onError }: { activeTurnId: string | null; onError: (error: ApiError) => void }) {
  const mode = useWorkspaceStore((state) => state.inspectorMode);
  const citation = useWorkspaceStore((state) => state.selectedCitation);
  const liveEvents = useWorkspaceStore((state) => state.events);
  const setMode = useWorkspaceStore((state) => state.setInspectorMode);
  const trace = useQuery({
    queryKey: ["trace", activeTurnId],
    queryFn: () => api.trace(activeTurnId!),
    enabled: Boolean(activeTurnId && mode === "trace"),
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      return items.some((event) => ["complete", "error", "paused"].includes(event.event)) ? false : 1_000;
    },
  });
  const preview = useQuery({ queryKey: ["preview", citation?.citationId], queryFn: () => api.preview(citation!.citationId), enabled: Boolean(citation && mode === "evidence") });
  const exportTrace = async () => { if (!activeTurnId) return; try { await api.exportTrace(activeTurnId); } catch (cause) { onError(asApiError(cause)); } };
  const mergedTrace = useMemo(() => {
    const byId = new Map((trace.data?.items ?? []).map((event) => [event.id, event]));
    liveEvents.forEach((event) => byId.set(event.id, event));
    return trace.data ? { ...trace.data, items: [...byId.values()].sort((left, right) => left.seq - right.seq) } : liveEvents.length > 0 ? { items: liveEvents, redacted: true } : undefined;
  }, [liveEvents, trace.data]);
  return <div className="inspector-panel"><div className="inspector-header"><div><p className="eyebrow">INSPECTOR</p><h2>{citation ? citation.citationId : mode === "trace" ? "研究轨迹" : "检查器"}</h2></div><button className="icon-button subtle" aria-label="关闭检查器" title="关闭检查器" onClick={() => useWorkspaceStore.getState().selectCitation(null)} type="button"><X size={16} /></button></div><div className="segmented-control" role="tablist"><button className={mode === "evidence" ? "is-active" : ""} onClick={() => setMode("evidence")} role="tab" type="button"><BookOpen size={14} />证据</button><button className={mode === "trace" ? "is-active" : ""} onClick={() => setMode("trace")} role="tab" type="button"><History size={14} />Trace</button></div>{mode === "evidence" ? <EvidencePreview citation={citation} data={preview.data} isLoading={preview.isLoading} error={preview.error} /> : <TracePreview activeTurnId={activeTurnId} data={mergedTrace} isLoading={trace.isLoading && !liveEvents.length} onExport={() => void exportTrace()} />}</div>;
}

function EvidencePreview({ citation, data, isLoading, error }: { citation: Citation | null; data?: Record<string, unknown>; isLoading: boolean; error: Error | null }) {
  if (!citation) return <div className="inspector-empty"><BookOpen size={25} /><strong>选择一个引用</strong><span>答案中的脚注会在这里打开来源检查。</span></div>;
  if (["stale", "deleted", "unknown"].includes(citation.availability)) return <div className="inspector-empty"><ShieldAlert size={25} /><strong>{citation.availability === "stale" ? "来源已过期" : citation.availability === "deleted" ? "来源已删除" : "来源不可用"}</strong><span>{citation.documentName}<br /><span className="mono">{citation.documentRevision.slice(0, 20)}…</span></span></div>;
  if (isLoading) return <div className="loading-state compact"><LoaderCircle className="spin" size={20} /><span>正在加载证据</span></div>;
  if (error) return <div className="failure-block compact"><CircleAlert size={17} /><div><strong>evidence_unavailable</strong><p>来源加载失败，请稍后重试。</p></div></div>;
  const source = data?.source as Record<string, unknown> | undefined;
  const isPdf = citation.sourceKind === "pdf_page" || citation.sourceKind === "rendered_page";
  const sourceUrl = typeof source?.url === "string" ? source.url : `/api/v1/documents/${encodeURIComponent(citation.docId)}/source?documentRevision=${encodeURIComponent(citation.documentRevision)}`;
  const pdfUrl = `${sourceUrl}#page=${citation.physicalPage ?? 1}`;
  return <div className={`evidence-content${isPdf ? " is-pdf-preview" : ""}`}><div className="source-heading"><FileText size={16} /><div><strong>{citation.documentName}</strong><span>{citation.sourceKind === "markdown_lines" ? `第 ${citation.startLine}-${citation.endLine} 行` : `第 ${citation.physicalPage ?? "?"} 页`}</span></div></div><div className="revision-line"><span className="status-dot success" />CURRENT REVISION <span className="mono">{citation.documentRevision.slice(0, 18)}…</span></div>{isPdf ? <div className="pdf-preview-shell"><iframe className="pdf-preview" title={`${citation.documentName} 第 ${citation.physicalPage ?? "?"} 页`} src={pdfUrl} /></div> : <pre className="source-preview">{typeof source?.text === "string" ? source.text : JSON.stringify(source ?? {}, null, 2)}</pre>}</div>;
}

function TracePreview({ activeTurnId, data, isLoading, onExport }: { activeTurnId: string | null; data?: { items: WorkspaceEvent[]; redacted: boolean }; isLoading: boolean; onExport: () => void }) {
  const [filter, setFilter] = useState("all");
  const items = useMemo(() => filter === "all" ? data?.items ?? [] : (data?.items ?? []).filter((item) => item.event === filter), [data?.items, filter]);
  if (!activeTurnId) return <div className="inspector-empty"><History size={25} /><strong>没有活动轮次</strong><span>完成研究后可以查看公开执行轨迹。</span></div>;
  if (isLoading) return <div className="loading-state compact"><LoaderCircle className="spin" size={20} /><span>正在读取 Trace</span></div>;
  return <div className="trace-content"><div className="trace-toolbar"><span className="mono">{items.length} EVENTS</span><div className="trace-actions"><select aria-label="过滤 Trace" onChange={(event) => setFilter(event.target.value)} value={filter}><option value="all">全部</option><option value="phase">规划</option><option value="action">动作</option><option value="evidence">证据</option><option value="checkpoint">定位进展</option><option value="output">结果</option><option value="error">错误</option></select><button className="text-button" onClick={onExport} type="button"><Archive size={14} />导出</button></div></div>{items.map((item) => <TraceEventCard event={item} key={item.id} />)}</div>;
}

function TraceEventCard({ event }: { event: WorkspaceEvent }) {
  const progress = progressEventFromWorkspaceEvent(event);
  const facts = activityFacts(progress);
  return <details className="trace-item" open={event.event === "action"}>
    <summary className="trace-summary"><span className={`event-marker marker-${event.event}`} /><div><strong>{EVENT_LABEL[event.event] ?? event.event}</strong><p>{progress.message}</p></div><span className="mono">{String(event.seq).padStart(3, "0")}</span></summary>
    <div className="trace-detail">
      {progress.objective && <p><b>研究目的</b>{progress.objective}</p>}
      {progress.toolName && <p><b>工具</b>{TOOL_LABEL[progress.toolName] ?? progress.toolName}</p>}
      {facts.length > 0 && <p className="trace-location"><b>位置 / 结果</b><span>{facts.join(" · ")}</span></p>}
      {progress.errorCode && <p className="activity-error"><b>错误</b>{progress.errorCode}</p>}
      <small>仅显示公开研究摘要，不包含内部思维链。</small>
    </div>
  </details>;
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
