import { apiClient } from "./client";
import {
  OrganizationResponse,
  OrganizationCreate,
  OrganizationUpdate,
  OrganizationMemberResponse,
  OrganizationInvitationResponse,
  OrganizationInvitationCreate,
  OrgRole,
  SuccessResponse,
} from "@/types/platform";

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
   * Create new organization / workspace during onboarding.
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
  updateOrganization: async (orgId: string, payload: OrganizationUpdate): Promise<OrganizationResponse> => {
    const res = await apiClient.patch<SuccessResponse<OrganizationResponse>>(`/organizations/${orgId}`, payload, {
      organizationId: orgId,
    });
    return res.data;
  },

  // ── Member Management ──────────────────────────────────────────────────────

  listMembers: async (orgId: string): Promise<OrganizationMemberResponse[]> => {
    const res = await apiClient.get<SuccessResponse<OrganizationMemberResponse[]>>(
      `/organizations/${orgId}/members`,
      { organizationId: orgId }
    );
    return res.data;
  },

  updateMemberRole: async (
    orgId: string,
    memberId: string,
    role: OrgRole
  ): Promise<OrganizationMemberResponse> => {
    const res = await apiClient.patch<SuccessResponse<OrganizationMemberResponse>>(
      `/organizations/${orgId}/members/${memberId}`,
      { role },
      { organizationId: orgId }
    );
    return res.data;
  },

  removeMember: async (orgId: string, memberId: string): Promise<void> => {
    await apiClient.delete<SuccessResponse<{ removed: boolean }>>(
      `/organizations/${orgId}/members/${memberId}`,
      { organizationId: orgId }
    );
  },

  // ── Invitations ────────────────────────────────────────────────────────────

  listInvitations: async (orgId: string): Promise<OrganizationInvitationResponse[]> => {
    const res = await apiClient.get<SuccessResponse<OrganizationInvitationResponse[]>>(
      `/organizations/${orgId}/invitations`,
      { organizationId: orgId }
    );
    return res.data;
  },

  inviteMember: async (
    orgId: string,
    payload: OrganizationInvitationCreate
  ): Promise<OrganizationInvitationResponse> => {
    const res = await apiClient.post<SuccessResponse<OrganizationInvitationResponse>>(
      `/organizations/${orgId}/invitations`,
      payload,
      { organizationId: orgId }
    );
    return res.data;
  },

  revokeInvitation: async (orgId: string, invitationId: string): Promise<void> => {
    await apiClient.delete<SuccessResponse<{ revoked: boolean }>>(
      `/organizations/${orgId}/invitations/${invitationId}`,
      { organizationId: orgId }
    );
  },

  acceptInvitation: async (token: string): Promise<OrganizationMemberResponse> => {
    const res = await apiClient.post<SuccessResponse<OrganizationMemberResponse>>(
      `/organizations/invitations/${encodeURIComponent(token)}/accept`,
      {}
    );
    return res.data;
  },
};
