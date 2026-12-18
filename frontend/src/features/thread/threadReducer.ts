import type { PendingApproval, SessionStatus, SessionView } from "@/api/types";
import type { ApiError } from "@/api/client";

export interface ThreadState {
  view: SessionView | null;
  liveText: string;
  loading: boolean;
  loadError: ApiError | null;
}

export type ThreadAction =
  | { type: "reset" }
  | { type: "loading" }
  | { type: "load_error"; error: ApiError }
  | { type: "initial"; view: SessionView }
  | { type: "snapshot"; view: SessionView }
  | { type: "refresh"; view: SessionView }
  | { type: "live"; delta: { kind?: string; delta?: string } }
  | { type: "approval"; approval: PendingApproval }
  | { type: "approval_resolved"; approvalId: string }
  | { type: "status"; status: SessionStatus }
  | { type: "clear_live" };

export const initialThreadState: ThreadState = {
  view: null,
  liveText: "",
  loading: false,
  loadError: null,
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

export function threadReducer(state: ThreadState, action: ThreadAction): ThreadState {
  switch (action.type) {
    case "reset":
      return initialThreadState;
    case "loading":
      return { ...initialThreadState, loading: true };
    case "load_error":
      return { view: null, liveText: "", loading: false, loadError: action.error };
    case "initial":
      return {
        view: action.view,
        liveText: action.view.liveText ?? "",
        loading: false,
        loadError: null,
      };
    case "snapshot":
      return {
        view: action.view,
        liveText: action.view.liveText ?? "",
        loading: false,
        loadError: null,
      };
    case "refresh": {
      if (!state.view) {
        return {
          view: action.view,
          liveText: action.view.liveText ?? "",
          loading: false,
          loadError: null,
        };
      }
      const running = action.view.status === "running";
      return {
        ...state,
        view: action.view,
        liveText: running ? state.liveText : "",
        loading: false,
        loadError: null,
      };
    }
    case "live": {
      if (!state.view) return state;
      if (action.delta.kind !== undefined && action.delta.kind !== "text") return state;
      const chunk = action.delta.delta;
      if (typeof chunk !== "string" || !chunk) return state;
      return { ...state, liveText: state.liveText + chunk };
    }
    case "approval": {
      if (!state.view) return state;
      const approval = action.approval;
      return {
        ...state,
        view: withApprovals(state.view, (approvals) => {
          const rest = approvals.filter((item) => item.id !== approval.id);
          return [...rest, approval].sort(
            (left, right) => (left.createdAt ?? 0) - (right.createdAt ?? 0),
          );
        }),
      };
    }
    case "approval_resolved": {
      if (!state.view) return state;
      if (!state.view.pendingApprovals.some((item) => item.id === action.approvalId)) {
        return state;
      }
      return {
        ...state,
        view: withApprovals(state.view, (approvals) =>
          approvals.filter((item) => item.id !== action.approvalId),
        ),
      };
    }
    case "status": {
      if (!state.view) return state;
      const running = action.status === "running";
      return {
        ...state,
        view: {
          ...state.view,
          status: action.status,
          busy: running ? state.view.busy : false,
        },
        liveText: running ? state.liveText : "",
      };
    }
    case "clear_live":
      return state.liveText ? { ...state, liveText: "" } : state;
    default:
      return state;
  }
}

export function isThreadStreaming(state: ThreadState): boolean {
  return state.view?.status === "running" || Boolean(state.liveText);
}

export function isAwaitingApproval(view: SessionView | null): boolean {
  return Boolean(view?.pendingApprovals?.length);
}
