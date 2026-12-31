import { ApiError, apiRequest } from "./client";
import type {
  CloudKbHit,
  CloudOrder,
  CloudSessionItem,
  CloudStatusPayload,
  CloudTicketAttachment,
  CloudTicketDetail,
  CloudTicketPage,
  CloudUsageDetail,
} from "./types";

export const DEFAULT_CLOUD_CLIENT_NAME = "BookFriend";

export const cloudApi = {
  status: (signal?: AbortSignal) => apiRequest<CloudStatusPayload>("/api/cloud/status", { signal }),

  connectStart: (clientName: string = DEFAULT_CLOUD_CLIENT_NAME) =>
    apiRequest<CloudStatusPayload>("/api/cloud/connect/start", {
      method: "POST",
      body: { clientName },
    }),

  connectPoll: () => apiRequest<CloudStatusPayload>("/api/cloud/connect/poll", { method: "POST" }),

  saveToken: (token: string) =>
    apiRequest<CloudStatusPayload>("/api/cloud/token", {
      method: "POST",
      body: { token },
    }),

  disconnect: () => apiRequest<CloudStatusPayload>("/api/cloud/disconnect", { method: "POST" }),

  refresh: () => apiRequest<CloudStatusPayload>("/api/cloud/refresh", { method: "POST" }),

  markNoticeRead: (id: number) =>
    apiRequest<CloudStatusPayload>(`/api/cloud/notices/${id}/read`, { method: "POST" }),

  markAllNoticesRead: () =>
    apiRequest<CloudStatusPayload>("/api/cloud/notices/read-all", { method: "POST" }),

  createOrder: (productCode: string) =>
    apiRequest<CloudOrder>("/api/cloud/orders", { method: "POST", body: { productCode } }),

  orderStatus: (orderNo: string) =>
    apiRequest<CloudOrder>(`/api/cloud/orders/${encodeURIComponent(orderNo)}`),

  usageDetail: (requestId: string) =>
    apiRequest<CloudUsageDetail>(`/api/cloud/usage/${encodeURIComponent(requestId)}`),

  changePassword: (currentPassword: string, newPassword: string) =>
    apiRequest<CloudStatusPayload>("/api/cloud/password", {
      method: "POST",
      body: { currentPassword, newPassword },
    }),

  sessions: () => apiRequest<{ sessions: CloudSessionItem[] }>("/api/cloud/sessions"),

  renewSubscription: () =>
    apiRequest<CloudOrder>("/api/cloud/subscription/renew", { method: "POST" }),

  changePlan: (planCode: string) =>
    apiRequest<CloudStatusPayload>("/api/cloud/subscription/change-plan", {
      method: "POST",
      body: { planCode },
    }),

  cancelPlanChange: () =>
    apiRequest<CloudStatusPayload>("/api/cloud/subscription/change-plan", {
      method: "DELETE",
    }),

  tickets: (limit = 20) => apiRequest<CloudTicketPage>(`/api/cloud/tickets?limit=${limit}`),

  createTicket: (payload: {
    category: string;
    subject: string;
    description: string;
    requestId?: string;
    orderNo?: string;
  }) => apiRequest<CloudTicketDetail>("/api/cloud/tickets", { method: "POST", body: payload }),

  ticketDetail: (ticketNo: string) =>
    apiRequest<CloudTicketDetail>(`/api/cloud/tickets/${encodeURIComponent(ticketNo)}`),

  replyTicket: (ticketNo: string, body: string) =>
    apiRequest<CloudTicketDetail>(`/api/cloud/tickets/${encodeURIComponent(ticketNo)}/messages`, {
      method: "POST",
      body: { body },
    }),

  rateTicket: (ticketNo: string, satisfied: boolean, note?: string) =>
    apiRequest<CloudTicketDetail>(
      `/api/cloud/tickets/${encodeURIComponent(ticketNo)}/satisfaction`,
      {
        method: "POST",
        body: { satisfied, ...(note?.trim() ? { note: note.trim() } : {}) },
      },
    ),

  kbSearch: (query: string) =>
    apiRequest<CloudKbHit[]>(`/api/cloud/kb?q=${encodeURIComponent(query)}`),

  kbFeedback: (articleId: number, helpful: boolean) =>
    apiRequest<{ id: number; helpfulCount: number; unhelpfulCount: number }>(
      `/api/cloud/kb/${articleId}/feedback`,
      { method: "POST", body: { helpful } },
    ),

  uploadTicketAttachment: (ticketNo: string, file: File) => {
    const form = new FormData();
    form.append("file", file, file.name);
    return apiRequest<CloudTicketAttachment>(
      `/api/cloud/tickets/${encodeURIComponent(ticketNo)}/attachments`,
      { method: "POST", rawBody: form },
    );
  },

  downloadTicketAttachment: async (ticketNo: string, attachmentId: number): Promise<Blob> => {
    const response = await fetch(
      `/api/cloud/tickets/${encodeURIComponent(ticketNo)}/attachments/${attachmentId}`,
      { credentials: "same-origin" },
    );
    if (!response.ok) {
      let message = `下载失败（HTTP ${response.status}）`;
      try {
        const data = (await response.json()) as { error?: { message?: string } };
        if (data.error?.message) message = data.error.message;
      } catch {
        // Non-JSON error body: keep the HTTP fallback message.
      }
      throw new ApiError(message, {
        code: `HTTP_${response.status}`,
        status: response.status,
        retryable: false,
      });
    }
    return response.blob();
  },

  revokeSession: (familyId: string) =>
    apiRequest<{ sessions: CloudSessionItem[] }>(
      `/api/cloud/sessions/${encodeURIComponent(familyId)}`,
      { method: "DELETE" },
    ),
};
