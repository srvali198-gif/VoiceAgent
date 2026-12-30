import { apiClient } from "./client";
import { SuccessResponse } from "@/types/backend";

export interface RetentionPolicy {
  data_category: string;
  retention_days: number | null;
  purpose?: string | null;
  legal_basis?: string | null;
}

export interface OrgMember {
  id: string;
  user_id: string;
  role: string;
  created_at: string;
  user?: { id: string; email: string; full_name?: string | null } | null;
}

const opts = (orgId: string) => ({ organizationId: orgId });

export const privacyApi = {
  /** GET /organizations/{id}/privacy/retention-policies (policy text; no automatic deletion job yet) */
  retention: async (orgId: string) =>
    (await apiClient.get<SuccessResponse<RetentionPolicy[]>>(`/organizations/${orgId}/privacy/retention-policies`, opts(orgId))).data,
  /** GET /organizations/{id}/privacy/data-inventory */
  inventory: async (orgId: string) =>
    (await apiClient.get<SuccessResponse<Record<string, unknown>[]>>(`/organizations/${orgId}/privacy/data-inventory`, opts(orgId))).data,
  // erasure-requests is deliberately not read here: that GET also runs compliance_resolve_pending_erasures().
  /** GET /organizations/{id}/members */
  members: async (orgId: string) =>
    (await apiClient.get<SuccessResponse<OrgMember[]>>(`/organizations/${orgId}/members`, opts(orgId))).data,
};
