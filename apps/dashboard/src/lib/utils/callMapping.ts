import { CallResponse } from "@/types/backend";
import {
  CallIntelligenceRecord,
  CallLifecycleStatus,
  CallOutcomeType,
} from "@/types/callIntelligence";
import { RecentCallRecord, LiveCallItem } from "@/types/dashboard";

export function formatDuration(seconds: number): string {
  if (!seconds || seconds <= 0) return "0s";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  if (m === 0) return `${s}s`;
  return `${m}m ${s}s`;
}

export function formatTimeAgo(isoString: string): string {
  if (!isoString) return "Recently";
  const date = new Date(isoString);
  const now = new Date();
  const diffSec = Math.floor((now.getTime() - date.getTime()) / 1000);
  if (diffSec < 60) return "Just now";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return date.toLocaleDateString();
}

export function mapBackendStatusToLifecycle(status: string): CallLifecycleStatus {
  switch (status) {
    case "in_progress":
      return "in-progress";
    case "no_answer":
      return "no-answer";
    case "completed":
      return "completed";
    case "failed":
      return "failed";
    case "busy":
      return "busy";
    case "queued":
      return "queued";
    case "cancelled": return "cancelled";
    default: return "starting";
  }
}


/** Plain-word outcome for each call (worked out by the backend from what the caller said). */
const OUTCOME_LABELS: Record<string, CallOutcomeType> = {
  interested: "Interested",
  not_interested: "Not interested",
  callback_requested: "Follow-up requested",
  opted_out: "Asked not to call",
  dropped_early: "Call dropped early",
  no_conversation: "Caller did not speak",
  needs_review: "Needs a look",
  busy: "Busy",
  no_answer: "No answer",
  failed: "Call failed",
};

export function outcomeFromLabel(label?: string | null): CallOutcomeType | undefined {
  return label ? OUTCOME_LABELS[label] : undefined;
}

export function mapCallResponseToIntelligence(call: CallResponse): CallIntelligenceRecord {
  const lifecycle = mapBackendStatusToLifecycle(call.status);
  const durSec = call.duration_seconds || 0;
  const startTime = call.started_at || call.start_time || call.created_at;
  const dateObj = new Date(startTime);

  const meta = (call.metadata || {}) as Record<string, string | undefined>;
  const summaryObj = call.summary as {
    sentiment?: string;
    intent?: string;
    summary?: string;
    summary_text?: string;
    key_topics?: string[];
    action_items?: string[];
  } | null | undefined;

  const sentiment = summaryObj?.sentiment;
  const sentimentScore = undefined;

  const outcome: CallOutcomeType =
    outcomeFromLabel(call.outcome?.label) ||
    (summaryObj?.intent as CallOutcomeType) ||
    "No useful outcome identified";

  const customerNum = call.customer_number || (call.direction==="outbound" ? call.receiver_number : call.caller_number) || "—";
  const summaryText =
    summaryObj?.summary ||
    summaryObj?.summary_text ||
    (lifecycle === "in-progress"
      ? "Provider has not reported a final status."
      : "No AI summary generated for this call.");

  return {
    id: call.id,
    contactName:
      meta.customer_name ||
      meta.caller_name ||
      customerNum,
    contactPhone: customerNum,
    contactEmail: meta.customer_email,
    contactOrg: meta.organization_name,
    callingPurpose: meta.purpose || "Unknown",
    campaignName: meta.campaign_name || "Unknown",
    campaignId: meta.campaign_id,
    callType: call.direction === "inbound" ? "inbound" : "outbound",
    agentId: call.agent_id || "default-agent",
    agentName: call.agent_name || meta.agent_name || "Unknown",
    agentRole: call.direction,
    language: call.language_detected || meta.language || "Unknown",
    date: dateObj.toLocaleDateString(),
    timestamp: dateObj.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
    duration: formatDuration(durSec),
    durationSeconds: durSec,
    lifecycleStatus: lifecycle,
    plannedStartTime: undefined,
    elapsedSeconds: lifecycle === "in-progress" ? durSec : undefined,
    conversationOutcome: outcome,
    sentiment: sentiment==="positive"||sentiment==="negative"||sentiment==="neutral"?sentiment:undefined,
    sentimentScore,
    keyPointsStatus: summaryObj ? "available" : "pending",
    transcriptStatus: call.status === "completed" || call.recording_url ? "available" : "unavailable",
    hasRecording: Boolean(call.recording_url),
    audioRecordingUrl: call.recording_url || undefined,
    groundedDocTitle: meta.grounded_doc_title,
    intent: summaryObj?.intent || "Unknown",
    summary: summaryText,
    generalKeyPoints: {
      shortSummary: summaryText,
      purposeOfConversation: meta.purpose || "Unknown",
      mainQuestions: summaryObj?.key_topics || [],
      needsAndInterests: [],
      factsSupplied: [],
      objectionsOrConcerns: [],
      statedPreferences: [],
      purchaseOrEnquiryIntent: "Undetermined",
      agreedActions: summaryObj?.action_items || [],
      followUpRequired: Boolean(
        summaryObj?.action_items && summaryObj.action_items.length > 0
      ),
      finalOutcome: call.status,
      unresolvedQuestions: [],
      notesForHumanTeam: call.disconnect_reason || call.error_message || "Unknown",
    },
    purposeSpecificFields: [],
    transcript: [],
  };
}

export function mapCallResponseToRecentCall(call: CallResponse): RecentCallRecord {
  const durSec = call.duration_seconds || 0;
  const startTime = call.started_at || call.start_time || call.created_at;
  const dateObj = new Date(startTime);

  const meta = (call.metadata || {}) as Record<string, string | undefined>;
  const summaryObj = call.summary as {
    sentiment?: string;
    intent?: string;
    summary?: string;
    summary_text?: string;
  } | null | undefined;

  const sentiment = summaryObj?.sentiment;
  const sentimentScore = undefined;
  const customerNum = call.customer_number || (call.direction==="outbound" ? call.receiver_number : call.caller_number) || "—";
  const summaryText =
    summaryObj?.summary ||
    summaryObj?.summary_text ||
    (call.status === "in_progress"
      ? "In progress..."
      : "Call logged. Detailed AI summary available in drawer.");

  return {
    id: call.id,
    contactNumber: customerNum,
    contactName:
      meta.customer_name ||
      meta.caller_name ||
      customerNum,
    agentName: call.agent_name || meta.agent_name || "Unknown",
    direction: call.direction,
    duration: formatDuration(durSec),
    durationSeconds: durSec,
    outcome:
      call.status === "completed"
        ? "Completed"
        : call.status === "no_answer"
        ? "No Answer"
        : call.status === "busy"
        ? "No Answer"
        : call.status === "failed"
        ? "Failed"
        : "Completed",
    timestamp: `${dateObj.toLocaleDateString()} ${dateObj.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
    })}`,
    timeAgo: formatTimeAgo(startTime),
    summary: summaryText,
    sentimentScore,
    qualification: summaryObj?.intent || "Unknown",
    transcriptSnippet: summaryText.slice(0, 100) || "Unknown",
    audioRecordingUrl: call.recording_url || undefined,
    callerName: meta.customer_name,
    callerNumber: customerNum,
    language: call.language_detected || meta.language || "Unknown",
    status: call.status,
    knowledgeDomainLabel: meta.purpose || "Unknown",
    groundedDocTitle: meta.grounded_doc_title,
  };
}

export function mapCallResponseToLiveCall(call: CallResponse): LiveCallItem {
  const durSec = call.duration_seconds || 0;
  const meta = (call.metadata || {}) as Record<string, string | undefined>;
  const summaryObj = call.summary as { sentiment?: string; intent?: string } | null | undefined;
  const sentiment =
    summaryObj?.sentiment === "negative"
      ? "frustrated"
      : summaryObj?.sentiment === "positive"
      ? "positive"
      : "neutral";
  const customerNum = call.customer_number || (call.direction==="outbound" ? call.receiver_number : call.caller_number) || "—";

  return {
    id: call.id,
    callerNumber: customerNum,
    callerName: meta.customer_name || customerNum,
    agentId: call.agent_id || "default-agent",
    agentName: call.agent_name || meta.agent_name || "Unknown",
    direction: call.direction,
    durationSeconds: durSec,
    durationFormatted: formatDuration(durSec),
    currentSentiment: sentiment,
    intent: summaryObj?.intent || "Unknown",
    latestSnippet: "Active WebSocket audio connection.",
    audioWaveLevels: [],
    startedAt: call.started_at || call.start_time || call.created_at,
    latencyMs: 140,
    transcript: [],
  };
}
