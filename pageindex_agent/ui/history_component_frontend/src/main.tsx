import { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { useVirtualizer } from "@tanstack/react-virtual";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Streamlit } from "streamlit-component-lib";
import type {
  Citation,
  ComponentEvent,
  HistoryPayload,
  Message,
  Turn,
} from "./types";
import "./styles.css";

const DESKTOP_MIN_FRAME_HEIGHT = 600;
const DESKTOP_MAX_FRAME_HEIGHT = 820;
const MOBILE_MIN_FRAME_HEIGHT = 500;
const MOBILE_MAX_FRAME_HEIGHT = 680;

function viewportHeight(): number {
  try {
    return Math.max(window.innerHeight, window.parent.innerHeight);
  } catch {
    return window.innerHeight;
  }
}

function frameHeight(): number {
  const mobile = window.innerWidth <= 700;
  const reservedHeight = mobile ? 210 : 280;
  const minimum = mobile ? MOBILE_MIN_FRAME_HEIGHT : DESKTOP_MIN_FRAME_HEIGHT;
  const maximum = mobile ? MOBILE_MAX_FRAME_HEIGHT : DESKTOP_MAX_FRAME_HEIGHT;
  return Math.min(maximum, Math.max(minimum, viewportHeight() - reservedHeight));
}

const STATUS_LABEL: Record<Turn["status"], string> = {
  running: "进行中",
  completed: "已完成",
  failed: "研究失败",
  interrupted: "已中断",
};

function formatCitation(citation: Citation): string {
  let locator = citation.documentName;
  if (citation.physicalPage !== null) locator += `, page ${citation.physicalPage}`;
  if (citation.startLine !== null) {
    locator += `, lines ${citation.startLine}-${citation.endLine}`;
  }
  if (citation.assetId) locator += `, asset ${citation.assetId}`;
  return `${citation.citationId} · ${locator} · ${citation.availability}`;
}

function retryAttempts(turns: Turn[]): Map<string, number> {
  const attempts = new Map<string, number>();
  turns.forEach((turn) => {
    const parentAttempt = turn.retryOfTurnId
      ? attempts.get(turn.retryOfTurnId) ?? 1
      : 0;
    attempts.set(turn.turnId, parentAttempt + 1);
  });
  return attempts;
}

function MarkdownContent({ content }: { content: string }) {
  return (
    <div className="pi-markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
    </div>
  );
}

function MessageCard({ message }: { message: Message }) {
  return (
    <article className={`pi-message pi-message-${message.role}`}>
      <div className="pi-message-role">
        {message.role === "user" ? "你" : "Agent"}
      </div>
      <MarkdownContent content={message.content} />
      {message.citations.length > 0 && (
        <details className="pi-details">
          <summary>引用（{message.citations.length}）</summary>
          <div className="pi-details-body">
            {message.citations.map((citation) => (
              <div className="pi-citation" key={citation.citationId}>
                [{formatCitation(citation)}]
              </div>
            ))}
          </div>
        </details>
      )}
    </article>
  );
}

function TurnCard({
  turn,
  attempt,
  hasRetryChild,
  retryPending,
  onRetry,
}: {
  turn: Turn;
  attempt: number;
  hasRetryChild: boolean;
  retryPending: boolean;
  onRetry: (turnId: string) => void;
}) {
  return (
    <section className="pi-turn-card" data-turn-id={turn.turnId}>
      <header className="pi-turn-header">
        <span>第 {turn.turnNumber} 轮</span>
        <span className={`pi-status pi-status-${turn.status}`}>
          {STATUS_LABEL[turn.status]}
        </span>
        {attempt > 1 && <span className="pi-attempt">第 {attempt} 次尝试</span>}
      </header>

      {turn.messages.map((message) => (
        <MessageCard key={message.messageId} message={message} />
      ))}

      {turn.failure && (
        <div className="pi-failure" role="alert">
          {turn.failure.publicMessage}
        </div>
      )}

      {turn.progressEvents.length > 0 && (
        <details className="pi-details">
          <summary>研究过程（{turn.progressEvents.length} 个阶段）</summary>
          <ol className="pi-progress-list">
            {turn.progressEvents.map((event, index) => (
              <li key={`${turn.turnId}-progress-${index}`}>{event.message}</li>
            ))}
          </ol>
        </details>
      )}

      {turn.status === "failed" || turn.status === "interrupted" ? (
        <button
          className="pi-retry-button"
          disabled={retryPending || hasRetryChild || !turn.failure?.retryable}
          onClick={() => onRetry(turn.turnId)}
          type="button"
        >
          {hasRetryChild ? "已有重试" : "重试"}
        </button>
      ) : null}
    </section>
  );
}

function Timeline({
  turns,
  activeTurnId,
  onSelect,
}: {
  turns: Turn[];
  activeTurnId: string | null;
  onSelect: (turnId: string) => void;
}) {
  const activeNodeRef = useRef<HTMLButtonElement | null>(null);
  const timelineTrackRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const node = activeNodeRef.current;
    const track = timelineTrackRef.current;
    if (!node || !track) return;
    const isHorizontal = getComputedStyle(track).flexDirection === "row";
    if (isHorizontal) {
      track.scrollTo({
        left: Math.max(0, node.offsetLeft - (track.clientWidth - node.clientWidth) / 2),
        behavior: "smooth",
      });
    } else {
      track.scrollTo({
        top: Math.max(0, node.offsetTop - (track.clientHeight - node.clientHeight) / 2),
        behavior: "smooth",
      });
    }
  }, [activeTurnId]);

  return (
    <aside className="pi-timeline" aria-label="研究节点">
      <div className="pi-timeline-label">研究节点</div>
      <div className="pi-timeline-track" ref={timelineTrackRef}>
        {turns.map((turn) => (
          <button
            aria-label={`第 ${turn.turnNumber} 轮 · ${STATUS_LABEL[turn.status]}`}
            className={`pi-timeline-node ${
              turn.turnId === activeTurnId ? "is-active" : ""
            }`}
            key={turn.turnId}
            onClick={() => onSelect(turn.turnId)}
            ref={turn.turnId === activeTurnId ? activeNodeRef : undefined}
            title={`第 ${turn.turnNumber} 轮 · ${STATUS_LABEL[turn.status]}\n${turn.messages.find((message) => message.role === "user")?.content ?? "问题内容不可用"}`}
            type="button"
          >
            {turn.turnNumber}
          </button>
        ))}
      </div>
    </aside>
  );
}

function HistoryApp({ payload }: { payload: HistoryPayload }) {
  const turns = payload.turns;
  const scrollRef = useRef<HTMLDivElement>(null);
  const previousConversation = useRef<string | null>(null);
  const previousTurnCount = useRef(0);
  const pendingActiveTurn = useRef<string | null>(null);
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null);
  const [nearBottom, setNearBottom] = useState(true);
  const [retryPendingTurnId, setRetryPendingTurnId] = useState<string | null>(null);
  const attempts = useMemo(() => retryAttempts(turns), [turns]);
  const retriedTurnIds = useMemo(
    () => new Set(turns.flatMap((turn) => (turn.retryOfTurnId ? [turn.retryOfTurnId] : []))),
    [turns],
  );
  const indexById = useMemo(
    () => new Map(turns.map((turn, index) => [turn.turnId, index])),
    [turns],
  );
  const virtualizer = useVirtualizer({
    count: turns.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 260,
    overscan: 5,
    getItemKey: (index) => turns[index]?.turnId ?? index,
  });
  const virtualItems = virtualizer.getVirtualItems();

  const scrollToTurn = (
    turnId: string,
    behavior: "auto" | "smooth" = "smooth",
    align: "start" | "center" | "end" = "start",
  ) => {
    const index = indexById.get(turnId);
    if (index === undefined) return;
    pendingActiveTurn.current = turnId;
    setActiveTurnId(turnId);
    virtualizer.scrollToIndex(index, { align, behavior });
  };

  const handleRetry = (turnId: string) => {
    if (retryPendingTurnId !== null) return;
    if (turns.some((turn) => turn.retryOfTurnId === turnId)) return;
    setRetryPendingTurnId(turnId);
    const event: ComponentEvent = { type: "retry", turnId };
    Streamlit.setComponentValue(event);
  };

  useEffect(() => {
    if (
      retryPendingTurnId !== null &&
      turns.some((turn) => turn.retryOfTurnId === retryPendingTurnId)
    ) {
      setRetryPendingTurnId(null);
    }
  }, [retryPendingTurnId, turns]);

  useEffect(() => {
    if (turns.length === 0) {
      previousConversation.current = payload.conversationId;
      previousTurnCount.current = 0;
      setActiveTurnId(null);
      return;
    }
    const isNewConversation = previousConversation.current !== payload.conversationId;
    if (isNewConversation) {
      previousConversation.current = payload.conversationId;
      requestAnimationFrame(() => {
        const lastTurn = turns[turns.length - 1];
        if (lastTurn) scrollToTurn(lastTurn.turnId, "auto", "end");
      });
    } else if (turns.length > previousTurnCount.current && nearBottom) {
      const lastTurn = turns[turns.length - 1];
      if (lastTurn) {
        requestAnimationFrame(() => scrollToTurn(lastTurn.turnId, "auto", "end"));
      }
    }
    previousTurnCount.current = turns.length;
  }, [payload.conversationId, turns, nearBottom]);

  useEffect(() => {
    const visible = virtualizer.getVirtualItems();
    if (visible.length === 0) return;
    const scrollElement = scrollRef.current;
    if (!scrollElement) return;
    const viewportTop = scrollElement.scrollTop;
    const viewportBottom = viewportTop + scrollElement.clientHeight;
    const visibleInViewport = visible.filter(
      (item) => item.end > viewportTop && item.start < viewportBottom,
    );
    const pendingTurnId = pendingActiveTurn.current;
    if (pendingTurnId) {
      const pendingIndex = indexById.get(pendingTurnId);
      const pendingItem = visible.find((item) => item.index === pendingIndex);
      const pendingIsVisible =
        pendingItem !== undefined &&
        pendingItem.end > viewportTop &&
        pendingItem.start < viewportBottom;
      if (pendingIsVisible) {
        pendingActiveTurn.current = null;
        setActiveTurnId(pendingTurnId);
        return;
      }
      return;
    }
    const first = visibleInViewport[0];
    const turn = first ? turns[first.index] : undefined;
    if (turn) setActiveTurnId(turn.turnId);
  }, [indexById, virtualItems, turns, virtualizer]);

  useEffect(() => {
    const element = scrollRef.current;
    if (!element) return;
    const updateBottomState = () => {
      const distance = element.scrollHeight - element.clientHeight - element.scrollTop;
      setNearBottom(distance <= 48);
    };
    updateBottomState();
    element.addEventListener("scroll", updateBottomState, { passive: true });
    return () => element.removeEventListener("scroll", updateBottomState);
  }, [payload.conversationId]);

  useEffect(() => {
    const syncFrameHeight = () => Streamlit.setFrameHeight(frameHeight());
    syncFrameHeight();
    window.addEventListener("resize", syncFrameHeight);
    return () => window.removeEventListener("resize", syncFrameHeight);
  }, []);

  const latestTurn = turns[turns.length - 1];
  const showLatestButton = Boolean(latestTurn && !nearBottom && activeTurnId !== latestTurn.turnId);

  return (
    <div className="pi-history-shell">
      <div className="pi-history-meta">
        <span>共 {turns.length} 轮</span>
        {showLatestButton && (
          <button
            className="pi-latest-button"
            onClick={() => latestTurn && scrollToTurn(latestTurn.turnId, "smooth", "end")}
            type="button"
          >
            跳转到最新
          </button>
        )}
      </div>
      <div className="pi-history-layout">
        <div className="pi-history-scroll" ref={scrollRef}>
          {turns.length === 0 ? (
            <div className="pi-empty">这段会话还没有研究记录。</div>
          ) : (
            <div
              className="pi-history-inner"
              style={{ height: `${virtualizer.getTotalSize()}px` }}
            >
              {virtualItems.map((virtualItem) => {
                const turn = turns[virtualItem.index];
                if (!turn) return null;
                return (
                  <div
                    className="pi-virtual-item"
                    data-index={virtualItem.index}
                    key={virtualItem.key}
                    ref={virtualizer.measureElement}
                    style={{
                      transform: `translateY(${virtualItem.start}px)`,
                    }}
                  >
                    <TurnCard
                      attempt={attempts.get(turn.turnId) ?? 1}
                      hasRetryChild={retriedTurnIds.has(turn.turnId)}
                      onRetry={handleRetry}
                      retryPending={retryPendingTurnId !== null}
                      turn={turn}
                    />
                  </div>
                );
              })}
            </div>
          )}
        </div>
        <Timeline activeTurnId={activeTurnId} onSelect={scrollToTurn} turns={turns} />
      </div>
    </div>
  );
}

const reactRoot = createRoot(document.getElementById("root")!);

function renderPayload(data: unknown) {
  if (!data || typeof data !== "object") return;
  const payload = data as HistoryPayload;
  reactRoot.render(<HistoryApp payload={payload} />);
}

Streamlit.events.addEventListener(Streamlit.RENDER_EVENT, (event) => {
  const renderEvent = event as CustomEvent<{ args: { data: unknown } }>;
  renderPayload(renderEvent.detail.args.data);
});
Streamlit.setComponentReady();
Streamlit.setFrameHeight(frameHeight());
