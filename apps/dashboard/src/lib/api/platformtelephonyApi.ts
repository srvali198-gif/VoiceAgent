import { apiClient } from "./client";
import {
  PhoneAssignmentResponse,
  PhoneNumberCreate,
  PhoneNumberResponse,
  SuccessResponse,
} from "@/types/platform";

export const telephonyApi = {
  /**
   * List phone numbers / DIDs provisioned for an organization.
   * Endpoint: GET /api/v1/organizations/{organization_id}/phone-numbers
   */
  listPhoneNumbers: async (
    orgId: string,
    status?: string
  ): Promise<PhoneNumberResponse[]> => {
    const query = status && status !== "all" ? `?status=${status}` : "";
    const endpoint = `/organizations/${orgId}/phone-numbers${query}`;
    const res = await apiClient.get<SuccessResponse<PhoneNumberResponse[]>>(endpoint, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Register a new inbound DID / ExoPhone number for the organization.
   * Endpoint: POST /api/v1/organizations/{organization_id}/phone-numbers
   */
  createPhoneNumber: async (
    orgId: string,
    payload: PhoneNumberCreate
  ): Promise<PhoneNumberResponse> => {
    const endpoint = `/organizations/${orgId}/phone-numbers`;
    const res = await apiClient.post<SuccessResponse<PhoneNumberResponse>>(
      endpoint,
      payload,
      { organizationId: orgId }
    );
    return res.data;
  },

  /**
   * Assign an inbound phone number to an AI Voice Agent.
   * Endpoint: POST /api/v1/organizations/{organization_id}/phone-numbers/{phone_id}/assign
   */
  assignAgentToPhone: async (
    orgId: string,
    phoneId: string,
    agentId: string,
    isActive: boolean = true
  ): Promise<PhoneAssignmentResponse> => {
    const endpoint = `/organizations/${orgId}/phone-numbers/${phoneId}/assign`;
    const res = await apiClient.post<SuccessResponse<PhoneAssignmentResponse>>(
      endpoint,
      { agent_id: agentId, is_active: isActive },
      { organizationId: orgId }
    );
    return res.data;
  },

  /**
   * Outbound PSTN calling - V2 Scope.
   * V1 is strictly Inbound AI Receptionist.
   */
  initiateCall: async (_params: unknown): Promise<{ callSid: string }> => {
    throw new Error(
      "Outbound calling is disabled in V1 (Inbound Scope Only). This capability is scheduled for V2 release."
    );
  },
};
