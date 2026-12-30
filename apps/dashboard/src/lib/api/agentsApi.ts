import { apiClient } from "./client";
import {
  AgentResponse,
  AgentConfigResponse,
  AgentConfigUpdate,
  AgentCreatePayload,
  OutboundStatusResponse,
  SuccessResponse,
} from "@/types/backend";

export interface VoicePreviewPayload {
  text: string;
  voice_id?: string;
  language_code?: string;
  pace?: number;
  speaking_rate?: number;
  speed?: number;
  pitch?: number;
  loudness?: number;
  include_ambience?: boolean;
  ambient_profile?: string;
}

export interface VoiceItemResponse {
  enabled_agent_ids?: string[];
  supported_languages?: string[];
  tone?: string;
  id: string;
  name: string;
  gender: string;
  language: string;
  description: string;
  accent: string;
  is_active: boolean;
  is_selected: boolean;
  provider: string;
  model: string;
  recommended_for: string[];
  tags: string[];
}

export interface AgentVoiceUpdateRequest {
  voice_id: string;
  pace?: number;
  speaking_rate?: number;
  ambient_enabled?: boolean;
  ambient_profile?: string;
  /** Name the agent says on calls. Empty = the picked voice's name. */
  persona_name?: string;
  /** Voice adjustments (bulbul:v3). Left out = keep the agent's current value. */
  pitch?: number;
  loudness?: number;
}

export interface VoicePreviewResult {
  audio_base64: string;
  duration_seconds: number;
  voice_id: string;
}

export const agentsApi = {
  /**
   * List configured AI voice agents for an organization with optional status filtering.
   * Endpoint: GET /api/v1/organizations/{organization_id}/agents
   */
  listAgents: async (orgId: string, statusFilter?: string): Promise<AgentResponse[]> => {
    const endpoint = statusFilter && statusFilter !== "all"
      ? `/organizations/${orgId}/agents?status=${encodeURIComponent(statusFilter)}`
      : `/organizations/${orgId}/agents`;
    const res = await apiClient.get<SuccessResponse<AgentResponse[]>>(endpoint, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Create a new AI agent or save draft in persistent database storage.
   * Endpoint: POST /api/v1/organizations/{organization_id}/agents
   */
  createAgent: async (orgId: string, payload: AgentCreatePayload): Promise<AgentResponse> => {
    const endpoint = `/organizations/${orgId}/agents`;
    const res = await apiClient.post<SuccessResponse<AgentResponse>>(endpoint, payload, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Publish an agent draft, validating voice/language and making it active.
   * Endpoint: POST /api/v1/organizations/{organization_id}/agents/{agent_id}/publish
   */
  publishAgent: async (orgId: string, agentId: string): Promise<AgentResponse> => {
    const endpoint = `/organizations/${orgId}/agents/${agentId}/publish`;
    const res = await apiClient.post<SuccessResponse<AgentResponse>>(endpoint, {}, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Delete or archive an agent draft (default active agents like Maya are protected).
   * Endpoint: DELETE /api/v1/organizations/{organization_id}/agents/{agent_id}
   */
  deleteAgent: async (orgId: string, agentId: string): Promise<void> => {
    const endpoint = `/organizations/${orgId}/agents/${agentId}`;
    await apiClient.delete<SuccessResponse<{ deleted_agent_id: string }>>(endpoint, {
      organizationId: orgId,
    });
  },

  /**
   * Retrieve authoritative outbound capability, Exotel account eligibility, and trial restrictions.
   * Endpoint: GET /api/v1/organizations/{organization_id}/phone-numbers/outbound-status
   */
  getOutboundStatus: async (orgId: string): Promise<OutboundStatusResponse> => {
    const endpoint = `/organizations/${orgId}/phone-numbers/outbound-status`;
    const res = await apiClient.get<SuccessResponse<OutboundStatusResponse>>(endpoint, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Get specific agent profile with neural voice config.
   * Endpoint: GET /api/v1/organizations/{organization_id}/agents/{agent_id}
   */
  getAgent: async (orgId: string, agentId: string): Promise<AgentResponse> => {
    const endpoint = `/organizations/${orgId}/agents/${agentId}`;
    const res = await apiClient.get<SuccessResponse<AgentResponse>>(endpoint, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Update agent system prompt, voice, and RAG configuration.
   * Endpoint: PATCH /api/v1/organizations/{organization_id}/agents/{agent_id}/config
   */
  updateAgentConfig: async (
    orgId: string,
    agentId: string,
    config: AgentConfigUpdate, publish = false
  ): Promise<AgentConfigResponse> => {
    const endpoint = `/organizations/${orgId}/agents/${agentId}/config` + (publish ? "?publish=true" : "");
    const res = await apiClient.patch<SuccessResponse<AgentConfigResponse>>(endpoint, config, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * List available Sarvam Bulbul Indian voices catalog.
   * Endpoint: GET /api/v1/organizations/{organization_id}/agents/voices
   */
  listPremiumVoices: async (orgId: string): Promise<VoiceItemResponse[]> =>
    (await apiClient.get<SuccessResponse<VoiceItemResponse[]>>(`/organizations/${orgId}/agents/voice-library/premium`, {organizationId:orgId})).data,

  listVoices: async (orgId: string): Promise<VoiceItemResponse[]> => {
    const endpoint = `/organizations/${orgId}/agents/voices`;
    const res = await apiClient.get<SuccessResponse<VoiceItemResponse[]>>(endpoint, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Get voice catalog with active status for a specific agent.
   * Endpoint: GET /api/v1/organizations/{organization_id}/agents/{agent_id}/voices
   */
  getAgentVoices: async (orgId: string, agentId: string): Promise<VoiceItemResponse[]> => {
    const endpoint = `/organizations/${orgId}/agents/${agentId}/voices`;
    const res = await apiClient.get<SuccessResponse<VoiceItemResponse[]>>(endpoint, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Update active telephony voice and acoustic ambience settings for an agent.
   * Endpoint: PATCH /api/v1/organizations/{organization_id}/agents/{agent_id}/voice
   */
  updateAgentVoice: async (
    orgId: string,
    agentId: string,
    payload: AgentVoiceUpdateRequest
  ): Promise<AgentConfigResponse> => {
    const endpoint = `/organizations/${orgId}/agents/${agentId}/voice`;
    const res = await apiClient.patch<SuccessResponse<AgentConfigResponse>>(endpoint, payload, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Preview neural voice synthesis using Sarvam Bulbul TTS via Backend.
   * Endpoint: POST /api/v1/organizations/{organization_id}/agents/preview-voice
   */
  previewVoice: async (
    orgId: string,
    payload: VoicePreviewPayload
  ): Promise<VoicePreviewResult> => {
    const endpoint = `/organizations/${orgId}/agents/preview-voice`;
    const res = await apiClient.post<SuccessResponse<VoicePreviewResult>>(endpoint, payload, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Preview neural voice synthesis for a specific agent and voice persona.
   * Endpoint: POST /api/v1/organizations/{organization_id}/agents/{agent_id}/voices/{voice_id}/preview
   */
  previewAgentVoice: async (
    orgId: string,
    agentId: string,
    voiceId: string,
    payload: VoicePreviewPayload
  ): Promise<VoicePreviewResult> => {
    const endpoint = `/organizations/${orgId}/agents/${agentId}/voices/${voiceId}/preview`;
    const res = await apiClient.post<SuccessResponse<VoicePreviewResult>>(endpoint, payload, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Transcribe microphone audio instruction using server-side Sarvam STT.
   * Endpoint: POST /api/v1/organizations/{organization_id}/agents/transcribe-instruction
   */
  transcribeInstruction: async (
    orgId: string,
    audioBlob: Blob,
    filename: string = "instruction.wav"
  ): Promise<{ transcription: string; language_code: string; duration_seconds: number }> => {
    const formData = new FormData();
    formData.append("file", audioBlob, filename);
    const endpoint = `/organizations/${orgId}/agents/transcribe-instruction`;
    const res = await apiClient.post<SuccessResponse<{ transcription: string; language_code: string; duration_seconds: number }>>(
      endpoint,
      formData,
      { organizationId: orgId, timeoutMs: 30000 }
    );
    return res.data;
  },

  /**
   * Automatically generate structured 14-section agent prompt from instruction requirements.
   * Endpoint: POST /api/v1/organizations/{organization_id}/agents/generate-prompt
   */
  generatePrompt: async (
    orgId: string,
    payload: {
      instruction: string;
      industry?: string;
      primary_language?: string;
      allowed_switch_languages?: string[];
      business_name?: string;
      agent_name?: string;
    }
  ): Promise<{
    system_prompt: string;
    sections: Record<string, string>;
    recommended_voice_id: string;
    primary_language: string;
    allowed_switch_languages: string[];
    original_instruction: string;
    industry_template: string;
  }> => {
    const endpoint = `/organizations/${orgId}/agents/generate-prompt`;
    const res = await apiClient.post<SuccessResponse<{
      system_prompt: string;
      sections: Record<string, string>;
      recommended_voice_id: string;
      primary_language: string;
      allowed_switch_languages: string[];
      original_instruction: string;
      industry_template: string;
    }>>(endpoint, payload, { organizationId: orgId, timeoutMs: 20000 });
    return res.data;
  },
};
