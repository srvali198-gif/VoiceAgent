import { apiClient } from "./client";

interface Envelope<T> {
  success: boolean;
  data: T;
  message?: string;
}

export interface WaPostCallShare {
  template_name: string;
  language?: string;
  header?: Record<string, unknown>;
  body_params?: string[];
}

export interface WaIntegration {
  connected: boolean;
  status: string;
  enabled?: boolean;
  mode?: string;
  business_account_id?: string | null;
  phone_number_id?: string | null;
  display_phone_number?: string | null;
  verified_name?: string | null;
  quality_rating?: string | null;
  platform_type?: string | null;
  connected_at?: string | null;
  history_sync_requested?: boolean;
  settings?: {
    chatbot_enabled: boolean;
    pause_bot_on_app_reply: boolean;
    allow_inferred_followup: boolean;
    post_call_shares: Record<string, WaPostCallShare>;
  };
}

export interface WaOnboardingConfig {
  app_id: string;
  config_id: string;
  graph_version: string;
  configured: boolean;
  integration: WaIntegration;
}

export interface WaConversation {
  id: string;
  contact_phone: string;
  contact_name: string;
  lead_id: string | null;
  status: "active" | "needs_human" | "resolved";
  bot_enabled: boolean;
  unread_count: number;
  last_message_at: string | null;
  last_message_preview: string | null;
  last_inbound_at: string | null;
  window_open: boolean;
  opted_out: boolean;
}

export interface WaMessage {
  id: string;
  direction: "inbound" | "outbound" | "echo";
  sender: "customer" | "bot" | "staff" | "business_app" | "campaign";
  message_type: string;
  body: string | null;
  status: string;
  failure_reason: string | null;
  created_at: string | null;
  sources?: string[] | null;
}

export interface WaTemplate {
  id: string;
  name: string;
  category: string;
  status: string;
  language: string;
  components: Array<Record<string, unknown>>;
  rejected_reason?: string | null;
}

export interface WaCampaign {
  id: string;
  name: string;
  template_name: string;
  template_language: string;
  status: "draft" | "scheduled" | "running" | "paused" | "completed" | "cancelled";
  consent_confirmed: boolean;
  audience: Record<string, unknown>;
  variable_mapping: Record<string, string>;
  total_recipients: number;
  sent_count: number;
  delivered_count: number;
  read_count: number;
  replied_count: number;
  failed_count: number;
  skipped_count: number;
  created_at: string | null;
  started_at: string | null;
  completed_at: string | null;
}

export interface WaAudiencePreview {
  matched: number;
  sendable: number;
  opted_out: number;
  invalid: number;
  duplicates: number;
  cap: number;
}

export interface WaTemplateCreate {
  name: string;
  category: "MARKETING" | "UTILITY";
  language: string;
  body_text: string;
  body_examples: string[];
  header_type?: "TEXT" | "IMAGE" | "DOCUMENT" | "VIDEO" | "LOCATION" | null;
  header_text?: string;
  footer_text?: string;
  quick_replies?: string[];
}

export interface WaCampaignCreate {
  name: string;
  template_name: string;
  template_language: string;
  variable_mapping: Record<string, string>;
  header?: Record<string, unknown>;
  audience: Record<string, unknown>;
  consent_confirmed: boolean;
}

const base = (orgId: string) => `/organizations/${orgId}/whatsapp`;
const opts = (orgId: string) => ({ organizationId: orgId, timeoutMs: 30000 });

async function unwrap<T>(p: Promise<Envelope<T>>): Promise<T> {
  return (await p).data;
}

export const whatsappApi = {
  onboardingConfig: (orgId: string) =>
    unwrap(apiClient.get<Envelope<WaOnboardingConfig>>(`${base(orgId)}/onboarding/config`, opts(orgId))),
  completeOnboarding: (orgId: string, body: { code: string; waba_id: string; phone_number_id: string; share_history: boolean }) =>
    unwrap(apiClient.post<Envelope<WaIntegration>>(`${base(orgId)}/onboarding/complete`, body, opts(orgId))),
  disconnect: (orgId: string) => unwrap(apiClient.post<Envelope<WaIntegration>>(`${base(orgId)}/disconnect`, {}, opts(orgId))),
  updateSettings: (orgId: string, body: Partial<NonNullable<WaIntegration["settings"]>>) =>
    unwrap(apiClient.patch<Envelope<WaIntegration>>(`${base(orgId)}/settings`, body, opts(orgId))),

  conversations: (orgId: string, params: { status?: string; q?: string } = {}) => {
    const qs = new URLSearchParams();
    if (params.status) qs.set("status", params.status);
    if (params.q) qs.set("q", params.q);
    const s = qs.toString();
    return unwrap(apiClient.get<Envelope<WaConversation[]>>(`${base(orgId)}/conversations${s ? `?${s}` : ""}`, opts(orgId)));
  },
  messages: (orgId: string, conversationId: string) =>
    unwrap(apiClient.get<Envelope<{ conversation: WaConversation; messages: WaMessage[] }>>(
      `${base(orgId)}/conversations/${conversationId}/messages`, opts(orgId))),
  reply: (orgId: string, conversationId: string, text: string, pauseBot = true) =>
    unwrap(apiClient.post<Envelope<WaMessage>>(`${base(orgId)}/conversations/${conversationId}/reply`, { text, pause_bot: pauseBot }, opts(orgId))),
  sendTemplate: (orgId: string, conversationId: string, body: { template_name: string; language: string; body_params: string[] }) =>
    unwrap(apiClient.post<Envelope<WaMessage>>(`${base(orgId)}/conversations/${conversationId}/template`, body, opts(orgId))),
  updateConversation: (orgId: string, conversationId: string, body: { bot_enabled?: boolean; status?: string }) =>
    unwrap(apiClient.patch<Envelope<WaConversation>>(`${base(orgId)}/conversations/${conversationId}`, body, opts(orgId))),

  templates: (orgId: string) => unwrap(apiClient.get<Envelope<WaTemplate[]>>(`${base(orgId)}/templates`, opts(orgId))),
  syncTemplates: (orgId: string) => unwrap(apiClient.post<Envelope<{ synced: number }>>(`${base(orgId)}/templates/sync`, {}, opts(orgId))),
  createTemplate: (orgId: string, body: WaTemplateCreate) =>
    unwrap(apiClient.post<Envelope<{ id: string; name: string; status: string }>>(`${base(orgId)}/templates`, body, opts(orgId))),

  campaigns: (orgId: string) => unwrap(apiClient.get<Envelope<WaCampaign[]>>(`${base(orgId)}/campaigns`, opts(orgId))),
  previewAudience: (orgId: string, audience: Record<string, unknown>) =>
    unwrap(apiClient.post<Envelope<WaAudiencePreview>>(`${base(orgId)}/campaigns/preview-audience`, audience, opts(orgId))),
  createCampaign: (orgId: string, body: WaCampaignCreate) =>
    unwrap(apiClient.post<Envelope<WaCampaign>>(`${base(orgId)}/campaigns`, body, opts(orgId))),
  startCampaign: (orgId: string, id: string) => unwrap(apiClient.post<Envelope<WaCampaign>>(`${base(orgId)}/campaigns/${id}/start`, {}, opts(orgId))),
  pauseCampaign: (orgId: string, id: string) => unwrap(apiClient.post<Envelope<WaCampaign>>(`${base(orgId)}/campaigns/${id}/pause`, {}, opts(orgId))),
  cancelCampaign: (orgId: string, id: string) => unwrap(apiClient.post<Envelope<WaCampaign>>(`${base(orgId)}/campaigns/${id}/cancel`, {}, opts(orgId))),

  optOuts: (orgId: string) =>
    unwrap(apiClient.get<Envelope<Array<{ phone: string; reason: string; created_at: string }>>>(`${base(orgId)}/opt-outs`, opts(orgId))),
  addOptOut: (orgId: string, phone: string) => unwrap(apiClient.post<Envelope<{ phone: string }>>(`${base(orgId)}/opt-outs`, { phone }, opts(orgId))),
  removeOptOut: (orgId: string, phone: string) =>
    unwrap(apiClient.delete<Envelope<{ phone: string }>>(`${base(orgId)}/opt-outs/${encodeURIComponent(phone)}`, opts(orgId))),
};
