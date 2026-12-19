import type { PendingApproval, SessionStatus, SessionView } from "@/api/types";
import type { ApiError } from "@/api/client";

export interface ThreadState {
  view: SessionView | null;
  liveText: string;
  /** Live reasoning deltas during the thinking phase; "" when none. */
  liveReasoning: string;
  loading: boolean;
  loadError: ApiError | null;
  /** Highest stream-frame seq applied to this state; frames with seq <= streamSeq are dropped. */
  streamSeq: number;
  /** streamSeq of the most recently adopted view; older refreshes are ignored. */
  viewSeq: number;
}

export type ThreadAction =
  | { type: "load_error"; error: ApiError }
  | { type: "initial"; view: SessionView }
  | { type: "snapshot"; view: SessionView }
  | { type: "refresh"; view: SessionView }
  | { type: "live"; seq?: number; delta: { kind?: string; delta?: string } }
  | { type: "event"; seq?: number; clearLive: boolean }
  | { type: "frame"; seq?: number }
  | { type: "approval"; seq?: number; approval: PendingApproval }
  | { type: "approval_resolved"; seq?: number; approvalId: string }
  | { type: "status"; seq?: number; status: SessionStatus };

export const initialThreadState: ThreadState = {
  view: null,
  liveText: "",
  liveReasoning: "",
  loading: false,
  loadError: null,
  streamSeq: -1,
  viewSeq: -1,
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
    loading: false,
    loadError: null,
    streamSeq: view.streamSeq,
    viewSeq: view.streamSeq,
  };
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
      // The view is ahead of every applied frame: adopt its live text and lift the floor
      // so in-flight frames <= incoming are dropped instead of re-appended.
      if (incoming > state.streamSeq) {
        return {
          ...state,
          view,
          liveText: view.liveText ?? "",
          liveReasoning: "",
          loading: false,
          loadError: null,
          streamSeq: incoming,
          viewSeq: incoming,
        };
      }
      // Local frames are at or ahead of the view (viewSeq <= incoming <= streamSeq).
      // When local frames lead, keep their status/busy/pendingApprovals; adopt the rest.
      const localAhead = incoming < state.streamSeq;
      const effectiveStatus = localAhead ? state.view.status : view.status;
      const nextView: SessionView = localAhead
        ? {
            ...view,
            status: state.view.status,
            busy: state.view.busy,
            pendingApprovals: state.view.pendingApprovals,
          }
        : view;
      return {
        ...state,
        view: nextView,
        liveText: effectiveStatus === "running" ? state.liveText : "",
        liveReasoning: effectiveStatus === "running" ? (state.liveReasoning ?? "") : "",
        loading: false,
        loadError: null,
        viewSeq: incoming,
      };
    }
    case "live": {
      if (!state.view) return state;
      const base = acceptFrame(state, action.seq);
      if (!base) return state;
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
      const hasLive = Boolean(base.liveText) || Boolean(base.liveReasoning);
      if (!action.clearLive || !hasLive) return base;
      return { ...base, liveText: "", liveReasoning: "" };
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
      };
    }
    default:
      return state;
  }
}
