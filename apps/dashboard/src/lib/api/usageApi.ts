import { apiClient } from "./client";
import { UsageSummaryResponse, SuccessResponse } from "@/types/backend";

export const usageApi = {
  /**
   * Get aggregated usage summary for an organization.
   * Endpoint: GET /api/v1/organizations/{organization_id}/usage/summary
   */
  getUsageSummary: async (
    orgId: string,
    fromDate?: string,
    toDate?: string
  ): Promise<UsageSummaryResponse> => {
    const query = new URLSearchParams();
    if (fromDate) query.set("from_date", fromDate);
    if (toDate) query.set("to_date", toDate);

    const qs = query.toString() ? `?${query.toString()}` : "";
    const endpoint = `/organizations/${orgId}/usage/summary${qs}`;
    const res = await apiClient.get<SuccessResponse<UsageSummaryResponse>>(endpoint, {
      organizationId: orgId,
    });
    return res.data;
  },
};

