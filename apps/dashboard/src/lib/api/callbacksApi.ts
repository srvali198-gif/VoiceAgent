import { apiClient } from "./client";
import { PaginatedResponse, SuccessResponse } from "@/types/backend";

export interface CallbackItem {
  id: string;
  organization_id: string;
  call_id?: string | null;
  agent_id?: string | null;
  destination_phone: string;
  callback_reason: string;
  consent_source: string;
  status: string;
  requested_time?: string | null;
  scheduled_at: string;
  next_attempt_at: string;
  attempt_count: number;
  max_attempts: number;
  last_attempt_status?: string | null;
  last_error_code?: string | null;
  created_at?: string | null;
}

export interface CallbackStats {
  total_scheduled: number;
  total_completed: number;
  total_exhausted: number;
  total_canceled: number;
  pending_due: number;
  in_progress: number;
  customer_requested: number;
  missed_call_triggered: number;
  answer_rate_pct: number;
}

const base = (orgId: string) => `/organizations/${orgId}`;

export const callbacksApi = {
  /** GET /organizations/{id}/callbacks */
  list: async (orgId: string, params: { page?: number; pageSize?: number; status?: string } = {}) => {
    const q = new URLSearchParams({ page: String(params.page || 1), page_size: String(params.pageSize || 20) });
    if (params.status && params.status !== "all") q.set("status", params.status);
    const res = await apiClient.get<PaginatedResponse<CallbackItem>>(`${base(orgId)}/callbacks?${q}`, { organizationId: orgId });
    const items = res.items ?? res.data ?? [];
    return { items, total: res.total ?? res.meta?.total ?? items.length };
  },
  /** GET /organizations/{id}/callback-stats */
  stats: async (orgId: string) =>
    (await apiClient.get<SuccessResponse<CallbackStats>>(`${base(orgId)}/callback-stats`, { organizationId: orgId })).data,
  /** POST /organizations/{id}/callbacks/{callback_id}/cancel (stops a pending callback; never dials) */
  cancel: async (orgId: string, id: string) =>
    (await apiClient.post<SuccessResponse<CallbackItem>>(`${base(orgId)}/callbacks/${id}/cancel`, {}, { organizationId: orgId })).data,
};
