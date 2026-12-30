import { apiClient } from "./client";
import { OrganizationResponse, OrganizationCreate, SuccessResponse } from "@/types/backend";

export const organizationsApi = {
  /**
   * List organizations for authenticated user.
   * Endpoint: GET /api/v1/organizations
   */
  listOrganizations: async (): Promise<OrganizationResponse[]> => {
    const res = await apiClient.get<SuccessResponse<OrganizationResponse[]>>("/organizations");
    return res.data;
  },

  /**
   * Create new organization / institution workspace.
   * Endpoint: POST /api/v1/organizations
   */
  createOrganization: async (payload: OrganizationCreate): Promise<OrganizationResponse> => {
    const res = await apiClient.post<SuccessResponse<OrganizationResponse>>("/organizations", payload);
    return res.data;
  },

  /**
   * Get organization profile and details.
   * Endpoint: GET /api/v1/organizations/{organization_id}
   */
  getOrganization: async (orgId: string): Promise<OrganizationResponse> => {
    const res = await apiClient.get<SuccessResponse<OrganizationResponse>>(`/organizations/${orgId}`, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Update organization profile and settings.
   * Endpoint: PATCH /api/v1/organizations/{organization_id}
   */
  updateOrganization: async (orgId: string, payload: Partial<OrganizationCreate>): Promise<OrganizationResponse> => {
    const res = await apiClient.patch<SuccessResponse<OrganizationResponse>>(`/organizations/${orgId}`, payload, {
      organizationId: orgId,
    });
    return res.data;
  },
};

