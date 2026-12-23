import type {
  ChatMessage,
  LiveDelta,
  PendingApproval,
  SessionMessagesPage,
  SessionStatus,
  SessionView,
} from "@/api/types";
import type { ApiError } from "@/api/client";

export interface LiveToolActivity {
  index: number;
  callId: string;
  name: string;
  detail: string;
  argsChars: number;
  argsComplete: boolean;
  phase: "preparing" | "ready";
}

export interface ThreadState {
  view: SessionView | null;
  liveText: string;
  /** Live reasoning deltas during the thinking phase; "" when none. */
  liveReasoning: string;
  /** Transient tool-call preparation rows emitted before assistant/message settles. */
  liveTools: LiveToolActivity[];
  loading: boolean;
  loadError: ApiError | null;
  /** Highest stream-frame seq applied to this state; frames with seq <= streamSeq are dropped. */
  streamSeq: number;
  /** streamSeq of the most recently adopted view; older refreshes are ignored. */
  viewSeq: number;
  loadingEarlier: boolean;
  earlierHasMore: boolean;
  earlierBefore: number | null;
  earlierVersion: number;
}

export type ThreadAction =
  | { type: "load_error"; error: ApiError }
  | { type: "initial"; view: SessionView }
  | { type: "snapshot"; view: SessionView }
  | { type: "refresh"; view: SessionView }
  | { type: "earlier_start" }
  | { type: "earlier"; page: SessionMessagesPage }
  | { type: "earlier_error" }
  | { type: "live"; seq?: number; delta: LiveDelta }
  | { type: "event"; seq?: number; clearLive: boolean }
  | { type: "frame"; seq?: number }
  | { type: "approval"; seq?: number; approval: PendingApproval }
  | { type: "approval_resolved"; seq?: number; approvalId: string }
  | { type: "status"; seq?: number; status: SessionStatus };

export const initialThreadState: ThreadState = {
  view: null,
  liveText: "",
  liveReasoning: "",
  liveTools: [],
  loading: false,
  loadError: null,
  streamSeq: -1,
  viewSeq: -1,
  loadingEarlier: false,
  earlierHasMore: false,
  earlierBefore: null,
  earlierVersion: 0,
};

function withApprovals(
  view: SessionView,
  update: (approvals: PendingApproval[]) => PendingApproval[],
): SessionView {
  return {
    ...view,
    pendingApprovals: update(view.pendingApprovals ?? []),
  };
}

/** Returns the state with streamSeq advanced past a fresh frame, or null if the frame is stale. */
function acceptFrame(state: ThreadState, seq: number | undefined): ThreadState | null {
  if (typeof seq !== "number") return state;
  if (seq <= state.streamSeq) return null;
  return { ...state, streamSeq: seq };
}

function adoptView(view: SessionView): ThreadState {
  return {
    view,
    liveText: view.liveText ?? "",
    liveReasoning: "",
    liveTools: [],
    loading: false,
    loadError: null,
    streamSeq: view.streamSeq,
    viewSeq: view.streamSeq,
    loadingEarlier: false,
    earlierHasMore: view.hasEarlierMessages ?? false,
    earlierBefore: view.nextBefore ?? null,
    earlierVersion: 0,
  };
}

function hasAnchors(messages: ChatMessage[]): boolean {
  return messages.every(
    (message) => typeof message.anchorSeq === "number" && Number.isFinite(message.anchorSeq),
  );
}

interface MergedViewMessages {
  messages: ChatMessage[];
  keptOlder: boolean;
}

function mergeViewMessages(existing: ChatMessage[], incoming: SessionView): MergedViewMessages {
  const incomingMessages = incoming.messages;
  if (existing.length === 0 || incomingMessages.length === 0) {
    return { messages: incomingMessages, keptOlder: false };
  }
  if (!hasAnchors(existing) || !hasAnchors(incomingMessages)) {
    return { messages: incomingMessages, keptOlder: false };
  }
  if (!incoming.hasEarlierMessages) {
    return { messages: incomingMessages, keptOlder: false };
  }
  const firstIncomingAnchor = incomingMessages[0]?.anchorSeq;
  if (typeof firstIncomingAnchor !== "number") {
    return { messages: incomingMessages, keptOlder: false };
  }
  const total = incoming.messagesTotal ?? incomingMessages.length;
  const allowedOlder = Math.max(0, total - incomingMessages.length);
  if (allowedOlder === 0) {
    return { messages: incomingMessages, keptOlder: false };
  }
  let older = existing.filter(
    (message) => typeof message.anchorSeq === "number" && message.anchorSeq < firstIncomingAnchor,
  );
  if (older.length > allowedOlder) older = older.slice(older.length - allowedOlder);
  if (older.length === 0) {
    return { messages: incomingMessages, keptOlder: false };
  }
  return { messages: [...older, ...incomingMessages], keptOlder: true };
}

function presentedCallIds(view: SessionView): Set<string> {
  return new Set(
    (view.presentations ?? []).map((item) => item.callId).filter((callId) => Boolean(callId)),
  );
}

function pruneLiveTools(
  tools: LiveToolActivity[],
  view: SessionView,
  running: boolean,
): LiveToolActivity[] {
  if (!running) return tools.length === 0 ? tools : [];
  if (tools.length === 0) return tools;
  const presented = presentedCallIds(view);
  if (presented.size === 0) return tools;
  const next = tools.filter((tool) => !tool.callId || !presented.has(tool.callId));
  return next.length === tools.length ? tools : next;
}

function applyLiveTool(state: ThreadState, delta: LiveDelta): ThreadState {
  if (delta.phase === "clear") {
    return state.liveTools.length === 0 ? state : { ...state, liveTools: [] };
  }
  if (typeof delta.index !== "number") return state;
  const phase = delta.phase === "ready" ? "ready" : "preparing";
  const current = state.liveTools.find((tool) => tool.index === delta.index);
  const next: LiveToolActivity = {
    index: delta.index,
    callId: delta.callId || current?.callId || "",
    name: delta.name || current?.name || "",
    detail: delta.detail ?? current?.detail ?? "",
    argsChars: typeof delta.argsChars === "number" ? delta.argsChars : (current?.argsChars ?? 0),
    argsComplete: delta.argsComplete ?? current?.argsComplete ?? phase === "ready",
    phase,
  };
  if (
    current &&
    current.callId === next.callId &&
    current.name === next.name &&
    current.detail === next.detail &&
    current.argsChars === next.argsChars &&
    current.argsComplete === next.argsComplete &&
    current.phase === next.phase
  ) {
    return state;
  }
  const liveTools = [...state.liveTools.filter((tool) => tool.index !== delta.index), next].sort(
    (left, right) => left.index - right.index,
  );
  return { ...state, liveTools };
}

export function threadReducer(state: ThreadState, action: ThreadAction): ThreadState {
  switch (action.type) {
    case "load_error":
      return { ...initialThreadState, loadError: action.error };
    case "initial":
    case "snapshot":
      return adoptView(action.view);
    case "refresh": {
      const view = action.view;
      const incoming = view.streamSeq;
      if (!state.view) return adoptView(view);
      // A view older than the last adopted one is a late/reconnected refresh: ignore it.
      if (incoming < state.viewSeq) return state;
      const merged = mergeViewMessages(state.view.messages, view);
      const earlierHasMore = merged.keptOlder
        ? state.earlierHasMore
        : (view.hasEarlierMessages ?? false);
      const earlierBefore = merged.keptOlder ? state.earlierBefore : (view.nextBefore ?? null);
      const mergedView: SessionView = {
        ...view,
        messages: merged.messages,
        hasEarlierMessages: earlierHasMore,
        nextBefore: earlierBefore,
      };
      if (incoming > state.streamSeq) {
        return {
          ...state,
          view: mergedView,
          liveText: view.liveText ?? "",
          liveReasoning: "",
          liveTools: pruneLiveTools(state.liveTools, mergedView, view.status === "running"),
          loading: false,
          loadError: null,
          streamSeq: incoming,
          viewSeq: incoming,
          earlierHasMore,
          earlierBefore,
        };
      }
      const localAhead = incoming < state.streamSeq;
      const effectiveStatus = localAhead ? state.view.status : mergedView.status;
      const nextView: SessionView = localAhead
        ? {
            ...mergedView,
            status: state.view.status,
            busy: state.view.busy,
            pendingApprovals: state.view.pendingApprovals,
          }
        : mergedView;
      return {
        ...state,
        view: nextView,
        liveText: effectiveStatus === "running" ? state.liveText : "",
        liveReasoning: effectiveStatus === "running" ? (state.liveReasoning ?? "") : "",
        liveTools: pruneLiveTools(state.liveTools, nextView, effectiveStatus === "running"),
        loading: false,
        loadError: null,
        viewSeq: incoming,
        earlierHasMore,
        earlierBefore,
      };
    }
    case "earlier_start":
      return state.loadingEarlier ? state : { ...state, loadingEarlier: true };
    case "earlier_error":
      return state.loadingEarlier ? { ...state, loadingEarlier: false } : state;
    case "earlier": {
      if (!state.view) return { ...state, loadingEarlier: false };
      const page = action.page;
      const existing = state.view.messages;
      const existingAnchors = new Set(
        existing
          .map((message) => message.anchorSeq)
          .filter((anchor): anchor is number => typeof anchor === "number"),
      );
      const prepend = page.messages.filter(
        (message) =>
          typeof message.anchorSeq !== "number" || !existingAnchors.has(message.anchorSeq),
      );
      const messages = prepend.length > 0 ? [...prepend, ...existing] : existing;
      const presentationByCall = new Map(
        state.view.presentations.map((presentation) => [presentation.callId, presentation]),
      );
      for (const presentation of page.presentations) {
        if (!presentationByCall.has(presentation.callId)) {
          presentationByCall.set(presentation.callId, presentation);
        }
      }
      const nextView: SessionView = {
        ...state.view,
        messages,
        presentations: [...presentationByCall.values()],
        messagesTotal: page.messagesTotal ?? state.view.messagesTotal,
        hasEarlierMessages: page.hasEarlierMessages,
        nextBefore: page.nextBefore,
      };
      return {
        ...state,
        view: nextView,
        loadingEarlier: false,
        earlierHasMore: page.hasEarlierMessages,
        earlierBefore: page.nextBefore,
        earlierVersion: prepend.length > 0 ? state.earlierVersion + 1 : state.earlierVersion,
      };
    }
    case "live": {
      if (!state.view) return state;
      const base = acceptFrame(state, action.seq);
      if (!base) return state;
      if (action.delta.kind === "tool") return applyLiveTool(base, action.delta);
      const chunk = action.delta.delta;
      if (action.delta.kind === "reasoning") {
        if (typeof chunk !== "string" || !chunk) return base;
        return { ...base, liveReasoning: (base.liveReasoning ?? "") + chunk };
      }
      if (action.delta.kind !== undefined && action.delta.kind !== "text") return base;
      if (typeof chunk !== "string" || !chunk) return base;
      return { ...base, liveText: base.liveText + chunk, liveReasoning: base.liveReasoning ?? "" };
    }
    case "event": {
      const base = acceptFrame(state, action.seq);
      if (!base) return state;
      const hasLive =
        Boolean(base.liveText) || Boolean(base.liveReasoning) || base.liveTools.length > 0;
      if (!action.clearLive || !hasLive) return base;
      return { ...base, liveText: "", liveReasoning: "", liveTools: [] };
    }
    case "frame": {
      const base = acceptFrame(state, action.seq);
      return base ?? state;
    }
    case "approval": {
      if (!state.view) return state;
      const base = acceptFrame(state, action.seq);
      if (!base?.view) return state;
      const approval = action.approval;
      return {
        ...base,
        view: withApprovals(base.view, (approvals) => {
          const rest = approvals.filter((item) => item.id !== approval.id);
          return [...rest, approval].sort(
            (left, right) => (left.createdAt ?? 0) - (right.createdAt ?? 0),
          );
        }),
      };
    }
    case "approval_resolved": {
      if (!state.view) return state;
      const base = acceptFrame(state, action.seq);
      if (!base?.view) return state;
      if (!base.view.pendingApprovals.some((item) => item.id === action.approvalId)) {
        return base;
      }
      return {
        ...base,
        view: withApprovals(base.view, (approvals) =>
          approvals.filter((item) => item.id !== action.approvalId),
        ),
      };
    }
    case "status": {
      if (!state.view) return state;
      const base = acceptFrame(state, action.seq);
      if (!base?.view) return state;
      const running = action.status === "running";
      return {
        ...base,
        view: {
          ...base.view,
          status: action.status,
          busy: running ? base.view.busy : false,
        },
        liveText: running ? base.liveText : "",
        liveReasoning: running ? (base.liveReasoning ?? "") : "",
        liveTools: running ? base.liveTools : [],
      };
    }
    default:
      return state;
  }
}
