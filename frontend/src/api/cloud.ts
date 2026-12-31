import { apiRequest } from "./client";
import type {
  CloudOrder,
  CloudSessionItem,
  CloudStatusPayload,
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

  revokeSession: (familyId: string) =>
    apiRequest<{ sessions: CloudSessionItem[] }>(
      `/api/cloud/sessions/${encodeURIComponent(familyId)}`,
      { method: "DELETE" },
    ),
};
