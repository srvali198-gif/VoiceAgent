import { apiClient } from "./client";

export interface DirectCounselorPayload {
  name: string;
  phone_number: string;
  country_code?: string;
  department?: string;
  ring_timeout_seconds: number;
  fallback_action?: string;
  fallback_message?: string;
  enabled?: boolean;
}

export interface CounselorMemberPayload {
  counselor_id?: string;
  name: string;
  phone_number: string;
  department?: string;
  priority_order: number;
  active: boolean;
}

export interface CounselorGroupPayload {
  name: string;
  department?: string;
  ring_timeout_seconds: number;
  fallback_action?: string;
  fallback_message?: string;
  enabled?: boolean;
  members: CounselorMemberPayload[];
}

export interface DirectCounselorData {
  id?: string;
  name: string;
  phone_number: string;
  country_code?: string;
  department?: string;
  verification_status: string;
  active: boolean;
}

export interface CounselorMemberData {
  id: string;
  counselor_id: string;
  name: string;
  phone_number: string;
  department?: string;
  priority_order: number;
  active: boolean;
  verification_status: string;
}

export interface CounselorGroupData {
  id?: string;
  name: string;
  department?: string;
  active: boolean;
  members: CounselorMemberData[];
}

export interface HandoffConfigData {
  organization_id: string;
  active_method: "direct_counselor" | "counselor_group";
  enabled: boolean;
  publication_status: "draft" | "validated" | "published" | "awaiting_provisioning";
  config_version: number;
  ring_timeout_seconds: number;
  fallback_action: string;
  fallback_message: string;
  direct_counselor?: DirectCounselorData | null;
  counselor_group?: CounselorGroupData | null;
  all_counselors: DirectCounselorData[];
}

export interface ValidationIssue {
  field: string;
  message: string;
  severity: "error" | "warning";
}

export interface HandoffValidationResult {
  is_valid: boolean;
  method: string;
  issues: ValidationIssue[];
  resolved_destination_count: number;
}

export interface HandoffHistoryItemData {
  id: string;
  call_id?: string | null;
  swaram_call_id?: string | null;
  handoff_method: string;
  counselor_name?: string | null;
  group_name?: string | null;
  destination_phone_number?: string | null;
  status: string;
  duration_seconds: number;
  failure_reason?: string | null;
  routing_attempts_count: number;
  answered_counselor_name?: string | null;
  created_at: string;
  completed_at?: string | null;
}

export const handoffApi = {
  async getConfig(organizationId: string): Promise<HandoffConfigData> {
    const res = await apiClient<{ success: boolean; data: HandoffConfigData }>(
      `/organizations/${organizationId}/handoff/config`
    );
    return res.data;
  },

  async saveDirectCounselor(
    organizationId: string,
    payload: DirectCounselorPayload
  ): Promise<HandoffConfigData> {
    const res = await apiClient<{ success: boolean; data: HandoffConfigData }>(
      `/organizations/${organizationId}/handoff/direct`,
      {
        method: "PUT",
        body: JSON.stringify(payload),
      }
    );
    return res.data;
  },

  async saveCounselorGroup(
    organizationId: string,
    payload: CounselorGroupPayload
  ): Promise<HandoffConfigData> {
    const res = await apiClient<{ success: boolean; data: HandoffConfigData }>(
      `/organizations/${organizationId}/handoff/group`,
      {
        method: "PUT",
        body: JSON.stringify(payload),
      }
    );
    return res.data;
  },

  async validateConfig(
    organizationId: string,
    method: "direct_counselor" | "counselor_group"
  ): Promise<HandoffValidationResult> {
    const res = await apiClient<{ success: boolean; data: HandoffValidationResult }>(
      `/organizations/${organizationId}/handoff/validate`,
      {
        method: "POST",
        body: JSON.stringify({ method }),
      }
    );
    return res.data;
  },

  async activateConfig(
    organizationId: string,
    method: "direct_counselor" | "counselor_group"
  ): Promise<HandoffConfigData> {
    const res = await apiClient<{ success: boolean; data: HandoffConfigData }>(
      `/organizations/${organizationId}/handoff/activate`,
      {
        method: "POST",
        body: JSON.stringify({ method }),
      }
    );
    return res.data;
  },

  async disableConfig(organizationId: string): Promise<HandoffConfigData> {
    const res = await apiClient<{ success: boolean; data: HandoffConfigData }>(
      `/organizations/${organizationId}/handoff/disable`,
      {
        method: "POST",
      }
    );
    return res.data;
  },

  async getHistory(
    organizationId: string,
    limit: number = 50,
    offset: number = 0
  ): Promise<HandoffHistoryItemData[]> {
    const res = await apiClient<{ success: boolean; data: HandoffHistoryItemData[] }>(
      `/organizations/${organizationId}/handoff/history?limit=${limit}&offset=${offset}`
    );
    return res.data;
  },
};

