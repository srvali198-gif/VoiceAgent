import { apiClient } from "./client";
import { LeadResponse, PaginatedResponse, SuccessResponse } from "@/types/backend";

export interface ListLeadsParams {
  page?: number;
  pageSize?: number;
  search?: string;
  status?: string;
  interestLevel?: string;
}

export const leadsApi = {
  /**
   * List admission leads captured during inbound voice conversations.
   * Endpoint: GET /api/v1/organizations/{organization_id}/leads
   */
  listLeads: async (
    orgId: string,
    params: ListLeadsParams = {}
  ): Promise<PaginatedResponse<LeadResponse>> => {
    const query = new URLSearchParams();
    query.set("page", String(params.page || 1));
    query.set("page_size", String(params.pageSize || 20));

    if (params.search) {
      query.set("search", params.search);
    }
    if (params.status && params.status !== "all") {
      query.set("status", params.status);
    }
    if (params.interestLevel && params.interestLevel !== "all") {
      query.set("interest_level", params.interestLevel);
    }

    const endpoint = `/organizations/${orgId}/leads?${query.toString()}`;
    return apiClient.get<PaginatedResponse<LeadResponse>>(endpoint, {
      organizationId: orgId,
    });
  },

  /**
   * Get single lead details.
   * Endpoint: GET /api/v1/organizations/{organization_id}/leads/{lead_id}
   */
  getLead: async (orgId: string, leadId: string): Promise<LeadResponse> => {
    const endpoint = `/organizations/${orgId}/leads/${leadId}`;
    const res = await apiClient.get<SuccessResponse<LeadResponse>>(endpoint, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Update lead disposition, status, or counselor notes.
   * Endpoint: PATCH /api/v1/organizations/{organization_id}/leads/{lead_id}
   */
  updateLead: async (
    orgId: string,
    leadId: string,
    updates: Partial<LeadResponse>
  ): Promise<LeadResponse> => {
    const endpoint = `/organizations/${orgId}/leads/${leadId}`;
    const res = await apiClient.patch<SuccessResponse<LeadResponse>>(endpoint, updates, {
      organizationId: orgId,
    });
    return res.data;
  },
};

