/**
 * Callwise AI Voice Receptionist Platform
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

export type OrgRole = "owner" | "admin" | "manager" | "counselor" | "staff" | "viewer" | string;

export interface UserOrgMembership {
  id?: string;
  organization_id: string;
  organization_name: string;
  organization_slug: string;
  institution_type: string;
  role: OrgRole;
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

export interface UserProfileUpdate {
  full_name?: string;
  phone_number?: string;
  avatar_url?: string;
}

// ==============================================================================
// 2. ORGANIZATIONS, MEMBERS & INVITATIONS
// ==============================================================================

export interface OrganizationResponse {
  id: string;
  name: string;
  slug: string;
  institution_type: string;
  website?: string | null;
  timezone: string;
  preferred_language?: string;
  operating_hours?: Record<string, unknown>;
  onboarding_completed?: boolean;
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
  preferred_language?: string;
  operating_hours?: Record<string, unknown>;
  onboarding_completed?: boolean;
  primary_contact_name?: string;
  primary_contact_phone?: string;
  primary_contact_email?: string;
  address?: Record<string, unknown>;
}

export interface OrganizationUpdate {
  name?: string;
  institution_type?: string;
  website?: string | null;
  timezone?: string;
  preferred_language?: string;
  operating_hours?: Record<string, unknown>;
  onboarding_completed?: boolean;
  primary_contact_name?: string | null;
  primary_contact_phone?: string | null;
  primary_contact_email?: string | null;
  address?: Record<string, unknown>;
  is_active?: boolean;
}

export interface OrganizationMemberResponse {
  id: string;
  organization_id: string;
  user_id: string;
  role: OrgRole;
  is_active: boolean;
  email?: string | null;
  full_name?: string | null;
  joined_at: string;
}

export interface OrganizationInvitationResponse {
  id: string;
  organization_id: string;
  email: string;
  role: OrgRole;
  status: "pending" | "accepted" | "revoked" | "expired" | string;
  token?: string | null;
  expires_at: string;
  accepted_at?: string | null;
  revoked_at?: string | null;
  created_at: string;
}

export interface OrganizationInvitationCreate {
  email: string;
  role: "admin" | "manager" | "counselor" | "staff" | "viewer";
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
  status:
    | "initiated"
    | "ringing"
    | "in_progress"
    | "completed"
    | "transferred"
    | "failed"
    | "no_answer"
    | "busy"
    | string;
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
// 4. AGENTS & VERSIONING
// ==============================================================================

export interface AgentConfigResponse {
  id: string;
  agent_id: string;
  organization_id?: string;
  system_prompt: string;
  welcome_message?: string | null;
  primary_language: string;
  supported_languages: string[];
  voice_id: string;
  voice_speed: number;
  vad_silence_threshold_ms: number;
  allow_barge_in: boolean;
  max_call_duration_seconds: number;
  human_handoff_enabled: boolean;
  human_handoff_number?: string | null;
  operating_hours?: Record<string, unknown>;
  custom_settings?: Record<string, unknown>;
  // Optional compatibility aliases
  language_code?: string;
  stt_provider?: string;
  tts_provider?: string;
  llm_provider?: string;
  llm_model?: string;
  created_at: string;
  updated_at: string;
}

export interface AgentResponse {
  id: string;
  organization_id: string;
  name: string;
  role?: string;
  description?: string | null;
  status?: "draft" | "testing" | "published" | "active" | "paused" | "archived" | string;
  published_version_id?: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  config?: AgentConfigResponse | null;
}

export interface AgentCreate {
  name: string;
  role?: string;
  description?: string;
  is_active?: boolean;
  status?: string;
}

export interface AgentUpdate {
  name?: string;
  role?: string;
  description?: string | null;
  is_active?: boolean;
  status?: string;
}

export interface AgentConfigUpdate {
  system_prompt?: string;
  welcome_message?: string | null;
  primary_language?: string;
  supported_languages?: string[];
  voice_id?: string;
  voice_speed?: number;
  vad_silence_threshold_ms?: number;
  allow_barge_in?: boolean;
  max_call_duration_seconds?: number;
  human_handoff_enabled?: boolean;
  human_handoff_number?: string | null;
  operating_hours?: Record<string, unknown>;
  custom_settings?: Record<string, unknown>;
}

export interface AgentConfigVersionResponse {
  id: string;
  agent_id: string;
  organization_id: string;
  version_number: number;
  status: "draft" | "published" | "archived" | string;
  config_snapshot: Record<string, unknown>;
  published_at?: string | null;
  published_by?: string | null;
  created_by?: string | null;
  created_at: string;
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
  file_url?: string | null;
  source_url?: string | null;
  file_name?: string | null;
  file_size_bytes?: number | null;
  mime_type?: string | null;
  category: "admissions" | "courses" | "fees" | "scholarships" | "hostel" | "placement" | "general" | string;
  status: "pending" | "processing" | "indexed" | "failed";
  total_chunks: number;
  chunk_count?: number;
  error_message?: string | null;
  metadata?: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeSearchResult {
  chunk_id: string;
  document_id: string;
  document_title: string;
  category: string;
  content: string;
  similarity: number;
  score?: number;
}

// ==============================================================================
// 6. TELEPHONY & PHONE NUMBERS
// ==============================================================================

export interface PhoneAssignmentResponse {
  id: string;
  organization_id: string;
  phone_number_id: string;
  agent_id: string;
  is_active: boolean;
  agent_name?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PhoneNumberCreate {
  phone_number: string;
  provider?: string;
  country_code?: string;
}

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
  assignment?: PhoneAssignmentResponse | null;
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
