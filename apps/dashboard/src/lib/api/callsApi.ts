import { apiClient } from "./client";
import {
  CallResponse,
  CallDetailResponse,
  PaginatedResponse,
  SuccessResponse,
} from "@/types/backend";

export interface ListCallsParams {
  page?: number;
  pageSize?: number;
  status?: string;
  direction?: "inbound" | "outbound" | "all";
  agentId?: string;
}

export const callsApi = {
  /**
   * List paginated inbound calls for an organization.
   * Endpoint: GET /api/v1/organizations/{organization_id}/calls
   */
  listCalls: async (
    orgId: string,
    params: ListCallsParams = {}
  ): Promise<PaginatedResponse<CallResponse>> => {
    const query = new URLSearchParams();
    query.set("page", String(params.page || 1));
    query.set("page_size", String(params.pageSize || 20));

    if (params.status && params.status !== "all") {
      query.set("status", params.status);
    }
    if (params.direction && params.direction !== "all") {
      query.set("direction", params.direction);
    }
    if (params.agentId && params.agentId !== "all") {
      query.set("agent_id", params.agentId);
    }

    const endpoint = `/organizations/${orgId}/calls?${query.toString()}`;
    const res = await apiClient.get<PaginatedResponse<CallResponse>>(endpoint, {
      organizationId: orgId,
    });
    return {
      ...res,
      items: res.data || [],
      total: res.meta?.total ?? (res.data?.length || 0),
    };
  },

  /**
   * Retrieve full details of a single call (including turn-by-turn transcripts and AI summary).
   * Endpoint: GET /api/v1/organizations/{organization_id}/calls/{call_id}
   */
  getCallDetails: async (
    orgId: string,
    callId: string
  ): Promise<CallDetailResponse> => {
    const endpoint = `/organizations/${orgId}/calls/${callId}`;
    const res = await apiClient.get<SuccessResponse<CallDetailResponse>>(endpoint, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Update call session properties (status, notes, duration).
   * Endpoint: PATCH /api/v1/organizations/{organization_id}/calls/{call_id}
   */
  updateCall: async (
    orgId: string,
    callId: string,
    updates: Partial<CallResponse>
  ): Promise<CallResponse> => {
    const endpoint = `/organizations/${orgId}/calls/${callId}`;
    const res = await apiClient.patch<SuccessResponse<CallResponse>>(endpoint, updates, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Get recording metadata for a call.
   * Endpoint: GET /api/v1/organizations/{organization_id}/calls/{call_id}/recording
   */
  getCallRecording: async (
    orgId: string,
    callId: string
  ): Promise<{ call_id: string; recording_url: string; stream_url: string; status: string; duration_seconds: number }> => {
    const endpoint = `/organizations/${orgId}/calls/${callId}/recording`;
    const res = await apiClient.get<SuccessResponse<{ call_id: string; recording_url: string; stream_url: string; status: string; duration_seconds: number }>>(endpoint, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Returns canonical authenticated streaming URL for audio player.
   */
  getRecordingStreamUrl: (orgId: string, callId: string): string => {
    return `/api/backend/organizations/${orgId}/calls/${callId}/recording/stream`;
  },
};
