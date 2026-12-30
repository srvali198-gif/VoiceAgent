import { apiClient } from "./client";
import { SuccessResponse } from "@/types/backend";

export type VoicePlan = "standard" | "premium";

export interface DIDRow {
  phone_id: string;
  number: string;
  organization_id: string;
  organization_name: string;
  plan: VoicePlan;
  /** agent = pinned on the agent, organization = org wallet plan, default = standard fallback */
  plan_source: "agent" | "organization" | "default";
  agent_id: string | null;
  agent_name: string | null;
  voice: string;
  status: string;
  assignment_active: boolean;
  knowledge_document_ids: string[];
  can_edit: boolean;
}

export interface DIDOrgOption {
  id: string;
  name: string;
  role: string;
  plan: VoicePlan;
  agents: { id: string; name: string; is_active: boolean }[];
  knowledge: { id: string; title: string; status: string }[];
}

export interface AvailableNumber {
  number: string;
  plan: VoicePlan;
  voice: string;
}

export interface DIDDirectory {
  numbers: DIDRow[];
  organizations: DIDOrgOption[];
  voice_labels: Record<string, string>;
  /** Numbers Callwise provides that no workspace uses yet (backend DID_POOL). */
  available?: AvailableNumber[];
  /** Platform admins may still type any number. */
  can_add_any_number?: boolean;
}

export interface DIDUpsert {
  phone_id?: string | null;
  number: string;
  organization_id: string;
  plan: VoicePlan;
  agent_id: string;
  knowledge_document_ids: string[];
}

export const didDirectoryApi = {
  /** GET /api/v1/did-directory: every number across the orgs this login belongs to. */
  list: async (): Promise<DIDDirectory> => {
    const res = await apiClient.get<SuccessResponse<DIDDirectory>>("/did-directory");
    return res.data;
  },

  /** POST /api/v1/did-directory/claim: take a Callwise-provided number for one agent. */
  claim: async (body: { organization_id: string; number: string; agent_id: string }): Promise<DIDDirectory> => {
    const res = await apiClient.post<SuccessResponse<DIDDirectory>>("/did-directory/claim", body, {
      organizationId: body.organization_id,
    });
    return res.data;
  },

  /** PUT /api/v1/did-directory: add a DID or edit its organization/plan/agent/knowledge mapping. */
  save: async (body: DIDUpsert): Promise<DIDDirectory> => {
    const res = await apiClient.put<SuccessResponse<DIDDirectory>>("/did-directory", body, {
      organizationId: body.organization_id,
    });
    return res.data;
  },
};
