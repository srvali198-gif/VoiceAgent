/**
 * Edu-Voice-AI & Callwise Voice Platform
 * Canonical Backend Contract Types (Synchronized with FastAPI backend/app/schemas)
 */

export interface SuccessResponse<T> {
  success: boolean;
  data: T;
  message?: string;
}

export interface PaginatedMeta {
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface PaginatedResponse<T> {
  success: boolean;
  data: T[];
  meta: PaginatedMeta;
  message?: string;
  items?: T[];
  total?: number;
}

// ==============================================================================
// 1. AUTH & USER IDENTITY
// ==============================================================================

export interface UserOrgMembership {
  id?: string;
  organization_id: string;
  organization_name: string;
  organization_slug: string;
  institution_type: string;
  role: "owner" | "admin" | "counselor" | "viewer" | string;
  joined_at: string;
}

export interface CurrentUserResponse {
  id: string;
  email: string;
  full_name?: string | null;
  phone_number?: string | null;
  avatar_url?: string | null;
  organizations: UserOrgMembership[];
}

// ==============================================================================
// 2. ORGANIZATIONS
// ==============================================================================

export interface OrganizationResponse {
  id: string;
  name: string;
  slug: string;
  institution_type: string;
  website?: string | null;
  timezone: string;
  primary_contact_name?: string | null;
  primary_contact_phone?: string | null;
  primary_contact_email?: string | null;
  address?: Record<string, unknown>;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface OrganizationCreate {
  name: string;
  slug: string;
  institution_type?: string;
  website?: string;
  timezone?: string;
  primary_contact_name?: string;
  primary_contact_phone?: string;
  primary_contact_email?: string;
}

// ==============================================================================
// 3. CALLS, TRANSCRIPTS & SUMMARIES
// ==============================================================================

export interface CallResponse {
  id: string;
  organization_id: string;
  agent_id?: string | null;
  phone_number_id?: string | null;
  provider_call_id: string; // Exotel Call SID
  caller_number: string;
  customer_number?: string;
  receiver_number: string;
  direction: "inbound" | "outbound";
  status: "initiated" | "ringing" | "in_progress" | "completed" | "failed" | "no_answer" | "busy" | string;
  started_at?: string | null;
  start_time?: string | null;
  answered_at?: string | null;
  ended_at?: string | null;
  end_time?: string | null;
  duration_seconds: number;
  recording_url?: string | null;
  transferred_to_human: boolean;
  transferred_to_phone?: string | null;
  handoff_reason?: string | null;
  handoff_at?: string | null;
  disconnect_reason?: string | null;
  error_message?: string | null;
  language_detected?: string | null;
  summary?: CallSummaryResponse | null;
  metadata?: Record<string, unknown>;
  /** What happened on the call, worked out from the transcript. */
  outcome?: { label: string; reason?: string } | null;
  /** Name of the AI agent that took the call. */
  agent_name?: string | null;
  /** Name the agent says on calls (its voice's name, e.g. "Varun"). */
  agent_spoken_name?: string | null;
  /** Credits used by the call (charges net of refunds), in paise, and billed minutes. */
  credits_used_paise?: number | null;
  credit_minutes?: number | null;
  created_at: string;
  updated_at: string;
}

export interface CallTranscriptResponse {
  id: string;
  call_id: string;
  organization_id: string;
  speaker: "agent" | "caller" | string;
  message: string;
  language: string;
  confidence?: number | null;
  turn_index: number;
  audio_timestamp_offset_ms?: number | null;
  latency_ms?: number | null;
  created_at: string;
}

export interface CallSummaryResponse {
  id: string;
  call_id: string;
  organization_id: string;
  summary: string;
  summary_text?: string;
  sentiment?: "positive" | "neutral" | "negative" | "mixed" | string | null;
  intent?: string | null;
  key_topics: string[];
  action_items: string[];
  caller_satisfaction_score?: number | null;
  created_at: string;
}

export interface CallDetailResponse extends CallResponse {
  metadata: Record<string, unknown>;
  transcripts: CallTranscriptResponse[];
  summary?: CallSummaryResponse | null;
}

// ==============================================================================
// 4. AGENTS
// ==============================================================================

export interface AgentConfigResponse {
  voice_speed?: number;
  vad_silence_threshold_ms?: number;
  allow_barge_in?: boolean;
  max_call_duration_seconds?: number;
  human_handoff_enabled?: boolean;
  human_handoff_number?: string | null;
  operating_hours?: Record<string, unknown>;
  supported_languages?: string[];
  primary_language?: string | null;
  custom_settings?: Record<string, unknown> | null;
  welcome_message?: string | null;
  id: string;
  agent_id: string;
  system_prompt: string;
  language_code: string;
  voice_id: string;
  temperature: number;
  max_tokens: number;
  stt_provider: string;
  tts_provider: string;
  llm_provider: string;
  llm_model: string;
  vad_silence_timeout_ms: number;
  interruption_allowed: boolean;
  rag_enabled: boolean;
  rag_top_k: number;
  fallback_forward_number?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AgentResponse {
  agent_type?: string;
  id: string;
  organization_id: string;
  name: string;
  description?: string | null;
  is_active: boolean;
  status?: string; // "draft" | "published" | "archived"
  created_at: string;
  updated_at: string;
  config?: AgentConfigResponse | null;
}

export interface AgentCreatePayload {
  name: string;
  agent_type?: string;
  description?: string;
  is_active?: boolean;
  status?: string;
  config?: {
    primary_language?: string;
    supported_languages?: string[];
    voice_id?: string;
    voice_speed?: number;
    system_prompt: string;
    welcome_message?: string;
    allow_barge_in?: boolean;
    vad_silence_threshold_ms?: number;
    human_handoff_enabled?: boolean;
    custom_settings?: Record<string, unknown>;
  };
}

export interface OutboundStatusResponse {
  outbound_enabled: boolean;
  outbound_kill_switch: boolean;
  campaigns_enabled: boolean;
  campaign_kill_switch: boolean;
  callbacks_enabled: boolean;
  missed_call_callbacks_enabled: boolean;
  public_demo_enabled: boolean;
  public_demo_kill_switch: boolean;
  exotel_account_sid: string;
  exotel_account_type: string;
  exotel_kyc_status: string;
  trial_mode: boolean;
  approved_destinations: string[];
  carrier_restriction_message: string;
}

export interface AgentConfigUpdate {
  voice_speed?: number;
  vad_silence_threshold_ms?: number;
  allow_barge_in?: boolean;
  max_call_duration_seconds?: number;
  human_handoff_enabled?: boolean;
  human_handoff_number?: string | null;
  operating_hours?: Record<string, unknown>;
  welcome_message?: string | null;
  system_prompt?: string;
  language_code?: string;
  primary_language?: string;
  supported_languages?: string[];
  response_language_policy?: string;
  allowed_switch_languages?: string[];
  original_instruction?: string;
  industry_template?: string;
  custom_settings?: Record<string, unknown>;
  voice_id?: string;
  temperature?: number;
  max_tokens?: number;
  vad_silence_timeout_ms?: number;
  interruption_allowed?: boolean;
  rag_enabled?: boolean;
  rag_top_k?: number;
  fallback_forward_number?: string | null;
}

// ==============================================================================
// 5. KNOWLEDGE BASE (RAG)
// ==============================================================================

export interface KnowledgeDocumentResponse {
  id: string;
  organization_id: string;
  title: string;
  description?: string | null;
  source_type: string;
  source_url?: string | null;
  file_name?: string | null;
  file_size_bytes?: number | null;
  mime_type?: string | null;
  category: "admissions" | "courses" | "fees" | "scholarships" | "hostel" | "placement" | "general" | string;
  status: "pending" | "processing" | "indexed" | "failed";
  chunk_count?: number;
  total_chunks?: number;
  metadata?: Record<string, unknown> | null;
  error_message?: string | null;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeSearchResult {
  chunk_id: string;
  document_id: string;
  document_title: string;
  category: string;
  content: string;
  score: number;
}

// ==============================================================================
// 6. TELEPHONY & PHONE NUMBERS
// ==============================================================================

export interface PhoneNumberResponse {
  id: string;
  organization_id: string;
  phone_number: string;
  provider: "exotel" | string;
  country_code: string;
  status: "active" | "inactive" | "released" | string;
  label?: string | null;
  monthly_rental_inr?: number | null;
  per_minute_rate_inr?: number | null;
  assigned_agent_id?: string | null;
  assigned_agent_name?: string | null;
  created_at: string;
  updated_at: string;
}

// ==============================================================================
// 7. LEADS
// ==============================================================================

export interface LeadResponse {
  id: string;
  organization_id: string;
  source_call_id?: string | null;
  full_name?: string | null;
  phone_number: string;
  email?: string | null;
  interested_course?: string | null;
  qualification?: string | null;
  preferred_batch?: string | null;
  status: "new" | "contacted" | "qualified" | "enrolled" | "lost" | string;
  interest_level: "hot" | "warm" | "cold" | "high" | "medium" | "low" | string;
  lead_score?: number | null;
  notes?: string | null;
  assigned_to_user_id?: string | null;
  created_at: string;
  updated_at: string;
}

// ==============================================================================
// 8. USAGE & AUDIT
// ==============================================================================

export interface UsageSummaryResponse {
  organization_id: string;
  from_date: string;
  to_date: string;
  total_voice_minutes: number;
  total_calls_count: number;
  total_cost_inr: number;
  by_metric: Record<string, number>;
}
