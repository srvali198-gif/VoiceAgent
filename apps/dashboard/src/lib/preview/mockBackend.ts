/**
 * LOCAL UI PREVIEW ONLY.
 *
 * Active only when UI_PREVIEW_MOCK=true AND NODE_ENV !== "production" (set in .env.local on a developer
 * machine). Serves realistic sample data so the dashboard can be designed and reviewed without contacting
 * the production backend or Supabase. Production builds never enable this.
 */
import { NextResponse } from "next/server";

export const PREVIEW_ENABLED =
  process.env.UI_PREVIEW_MOCK === "true" && process.env.NODE_ENV !== "production";

const ORG_ID = "org-preview-0001";
const now = Date.now();
const iso = (minsAgo: number) => new Date(now - minsAgo * 60_000).toISOString();

export const previewUser = {
  id: "user-preview-0001",
  email: "preview.user@example.com",
  full_name: "Yasin",
  phone_number: "+91 81211 61040",
  avatar_url: null,
  organizations: [
    {
      id: ORG_ID,
      organization_id: ORG_ID,
      organization_name: "Indian College, Hyderabad",
      organization_slug: "indian-college",
      institution_type: "coaching",
      role: "owner",
      joined_at: iso(60 * 24 * 40),
    },
    {
      id: "org-preview-0002",
      organization_id: "org-preview-0002",
      organization_name: "Sunrise Hospital",
      organization_slug: "sunrise-hospital",
      institution_type: "hospital",
      role: "owner",
      joined_at: iso(60 * 24 * 10),
    },
  ],
};

const agentConfig = (agentId: string, lang: string, prompt: string) => ({
  id: `cfg-${agentId}`,
  agent_id: agentId,
  system_prompt: prompt,
  language_code: lang,
  voice_id: lang === "te-IN" ? "kavitha_te_conversation" : "simran_en_customer",
  temperature: 0.3,
  max_tokens: 150,
  stt_provider: "sarvam",
  tts_provider: "sarvam",
  llm_provider: "sarvam",
  llm_model: "sarvam-105b-conversations",
  vad_silence_timeout_ms: 400,
  interruption_allowed: true,
  rag_enabled: true,
  rag_top_k: 4,
  fallback_forward_number: "+91 63038 96093",
  welcome_message: "నమస్కారం అండి, నేను ఇండియన్ కాలేజ్ నుండి మాయ. చెప్పండి, ఎలా సహాయం చేయగలను?",
  created_at: iso(60 * 24 * 30),
  updated_at: iso(45),
});

const agents = [
  {
    id: "agent-maya",
    organization_id: ORG_ID,
    name: "Maya — Admissions Counselor",
    description: "Answers admission, course and batch questions in Telugu and English; hands over to a counselor on request.",
    is_active: true,
    status: "published",
    created_at: iso(60 * 24 * 30),
    updated_at: iso(45),
    config: agentConfig("agent-maya", "te-IN", "You are Maya, a friendly admissions counselor for Indian College, Hyderabad…"),
  },
  {
    id: "agent-ravi",
    organization_id: ORG_ID,
    name: "Ravi — Fee Reminders",
    description: "Polite outbound reminders for pending fee instalments.",
    is_active: false,
    status: "draft",
    created_at: iso(60 * 24 * 6),
    updated_at: iso(60 * 5),
    config: agentConfig("agent-ravi", "en-IN", "You are Ravi, calling parents about pending fee instalments…"),
  },
  {
    id: "agent-anu",
    organization_id: ORG_ID,
    name: "Anu — Demo Class Booking",
    description: "Books free demo classes for JEE and NEET aspirants.",
    is_active: true,
    status: "published",
    created_at: iso(60 * 24 * 12),
    updated_at: iso(60 * 26),
  },
];

type Turn = [speaker: "caller" | "agent", message: string, lang: string, latency?: number];

const callSeeds: Array<{
  id: string; mins: number; dur: number; status: string; lang: string; caller: string; handoff?: boolean;
  sentiment: string; intent: string; summary: string; topics: string[]; turns: Turn[];
}> = [
  {
    id: "call-0001", mins: 12, dur: 34, status: "completed", lang: "te-IN", caller: "+91 81211 61040", handoff: true,
    sentiment: "positive", intent: "talk_to_counselor",
    summary: "Caller asked about courses, then requested a human counselor. Call transferred to admissions.",
    topics: ["courses", "counselor"],
    turns: [
      ["agent", "నమస్కారం అండి, నేను ఇండియన్ కాలేజ్ నుండి మాయ. చెప్పండి, ఎలా సహాయం చేయగలను?", "te-IN"],
      ["caller", "మీ దగ్గర ఏమేమి కోర్సులు ఉన్నాయండి?", "te-IN"],
      ["agent", "మా దగ్గర JEE, NEET కోచింగ్ ఉంది, repeater batches కూడా ఉన్నాయి. మీరు ఏ exam కి prepare అవుతున్నారు?", "te-IN", 706],
      ["caller", "సరే అండి, నాకు మీ హ్యూమన్ కౌన్సిలర్ తో మాట్లాడిస్తారా?", "te-IN"],
      ["agent", "దయచేసి వేచి ఉండండి, నేను మిమ్మల్ని అడ్మిషన్ కౌన్సిలర్‌తో కనెక్ట్ చేస్తాను.", "te-IN", 595],
    ],
  },
  {
    id: "call-0002", mins: 38, dur: 118, status: "completed", lang: "te-IN", caller: "+91 98480 22331",
    sentiment: "positive", intent: "course_inquiry",
    summary: "Parent asked about NEET repeater batch timings and hostel. Interested in the evening batch.",
    topics: ["neet", "repeater batch", "hostel"],
    turns: [
      ["agent", "నమస్కారం అండి, నేను ఇండియన్ కాలేజ్ నుండి మాయ. చెప్పండి, ఎలా సహాయం చేయగలను?", "te-IN"],
      ["caller", "NEET repeater batch ఎప్పుడు మొదలవుతుంది?", "te-IN"],
      ["agent", "NEET repeater batch డిసెంబర్ 2 న మొదలవుతుంది అండి. Morning లేదా evening లో ఏది కావాలి?", "te-IN", 642],
      ["caller", "Evening batch. Hostel facility ఉందా?", "te-IN"],
      ["agent", "అవునండి, boys మరియు girls కి వేరు వేరు hostels ఉన్నాయి. మా counselor ఇదే number కి call చేసి వివరాలు చెప్తారు.", "te-IN", 688],
    ],
  },
  {
    id: "call-0003", mins: 60 * 26, dur: 72, status: "completed", lang: "en-IN", caller: "+91 90000 45612",
    sentiment: "neutral", intent: "fee_inquiry",
    summary: "Student asked about JEE fees. Exact fee not in knowledge base; counselor follow-up offered.",
    topics: ["jee", "fees"],
    turns: [
      ["agent", "Hello! I'm Maya from Indian College. How can I help you?", "en-IN"],
      ["caller", "What is the fee for the JEE long-term batch?", "en-IN"],
      ["agent", "I don't have the confirmed fee right now. Our counselor can call you back on this same number with exact details.", "en-IN", 611],
      ["caller", "Okay, please do that.", "en-IN"],
      ["agent", "Sure, our counselor will call you shortly. Thank you!", "en-IN", 498],
    ],
  },
  {
    id: "call-0004", mins: 60 * 27, dur: 0, status: "no_answer", lang: "te-IN", caller: "+91 77020 11845",
    sentiment: "neutral", intent: "unknown", summary: "Caller hung up before speaking.", topics: [], turns: [],
  },
  {
    id: "call-0005", mins: 60 * 50, dur: 205, status: "completed", lang: "te-IN", caller: "+91 81430 99021",
    sentiment: "positive", intent: "demo_class",
    summary: "Booked a free JEE demo class for Saturday 10 AM.",
    topics: ["jee", "demo class"],
    turns: [
      ["agent", "నమస్కారం అండి, చెప్పండి, ఎలా సహాయం చేయగలను?", "te-IN"],
      ["caller", "Demo class ఉంటుందా?", "te-IN"],
      ["agent", "ఉంటుందండి, ఈ శనివారం ఉదయం 10 గంటలకు free JEE demo class ఉంది. Book చేయమంటారా?", "te-IN", 655],
      ["caller", "అవును, book చేయండి.", "te-IN"],
      ["agent", "సరే అండి, booking అయ్యింది. Saturday ఉదయం 10 కి కలుద్దాం!", "te-IN", 587],
    ],
  },
  {
    id: "call-0006", mins: 60 * 76, dur: 46, status: "failed", lang: "en-IN", caller: "+91 99490 31277",
    sentiment: "negative", intent: "unknown", summary: "Network drop during the call.", topics: [], turns: [],
  },
];

const calls = callSeeds.map((c) => ({
  id: c.id,
  organization_id: ORG_ID,
  agent_id: "agent-maya",
  phone_number_id: "pn-0001",
  provider_call_id: `exo_${c.id}`,
  caller_number: c.caller,
  customer_number: c.caller,
  receiver_number: "+91 40418 93649",
  direction: "inbound",
  status: c.status,
  started_at: iso(c.mins),
  start_time: iso(c.mins),
  answered_at: c.dur ? iso(c.mins) : null,
  ended_at: iso(c.mins - c.dur / 60),
  end_time: iso(c.mins - c.dur / 60),
  duration_seconds: c.dur,
  recording_url: c.dur ? `/api/backend/organizations/${ORG_ID}/calls/${c.id}/recording/stream` : null,
  transferred_to_human: !!c.handoff,
  transferred_to_phone: c.handoff ? "+91 63038 96093" : null,
  handoff_reason: c.handoff ? "Caller explicitly requested a human counselor" : null,
  handoff_at: c.handoff ? iso(c.mins - 0.4) : null,
  disconnect_reason: c.status === "failed" ? "network_error" : null,
  error_message: null,
  language_detected: c.lang,
  agent_name: "Maya — Admissions Counselor",
  // Same labels the backend's call_outcome classifier writes into calls.metadata.outcome.
  outcome:
    c.status === "failed" ? { label: "failed" } : c.status === "no_answer" ? { label: "no_answer" } : !c.dur ? { label: "no_conversation" }
    : c.handoff ? { label: "interested" } : c.dur < 40 ? { label: "dropped_early" } : c.dur > 150 ? { label: "interested" } : { label: "needs_review" },
  summary: {
    id: `sum-${c.id}`, call_id: c.id, organization_id: ORG_ID, summary: c.summary, summary_text: c.summary,
    sentiment: c.sentiment, intent: c.intent, key_topics: c.topics, action_items: c.handoff ? ["Counselor to follow up"] : [],
    caller_satisfaction_score: c.sentiment === "positive" ? 4.6 : c.sentiment === "neutral" ? 3.8 : 2.1, created_at: iso(c.mins),
  },
  metadata: {},
  created_at: iso(c.mins),
  updated_at: iso(c.mins),
}));

const transcriptsFor = (id: string) => {
  const seed = callSeeds.find((c) => c.id === id);
  return (seed?.turns || []).map(([speaker, message, language, latency], i) => ({
    id: `tr-${id}-${i}`, call_id: id, organization_id: ORG_ID, speaker, message, language,
    confidence: 0.95, turn_index: i, audio_timestamp_offset_ms: i * 6500, latency_ms: latency ?? null, created_at: iso(seed!.mins),
  }));
};

const knowledge = [
  ["kb-1", "JEE & NEET Course Catalogue 2026", "courses", "indexed", 42],
  ["kb-2", "Repeater Batch Timings", "admissions", "indexed", 9],
  ["kb-3", "Hostel Rules & Facilities", "hostel", "indexed", 14],
  ["kb-4", "Fee Structure 2026–27", "fees", "processing", 0],
  ["kb-5", "Scholarship Policy", "scholarships", "failed", 0],
].map(([id, title, category, status, chunks], i) => ({
  id, organization_id: ORG_ID, title, description: null, source_type: "upload", source_url: null,
  file_name: `${String(title).toLowerCase().replace(/[^a-z0-9]+/g, "-")}.pdf`, file_size_bytes: 180_000 + i * 52_000,
  mime_type: "application/pdf", category, status, chunk_count: chunks,
  error_message: status === "failed" ? "Could not read scanned pages. Upload a text PDF." : null,
  created_at: iso(60 * 24 * (i + 2)), updated_at: iso(60 * (i + 1)),
}));

const leads = [
  ["lead-1", "Sravani", "+91 98480 22331", "NEET Repeater (Evening)", "hot", "new", 88, "call-0002"],
  ["lead-2", "Sameer", "+91 81430 99021", "JEE Demo Class", "warm", "contacted", 72, "call-0005"],
  ["lead-3", null, "+91 90000 45612", "JEE Long-term", "warm", "new", 64, "call-0003"],
].map(([id, name, phone, course, interest, status, score, callId]) => ({
  id, organization_id: ORG_ID, source_call_id: callId, full_name: name, phone_number: phone, email: null,
  interested_course: course, qualification: "Intermediate", preferred_batch: null, status, interest_level: interest,
  lead_score: score, notes: null, assigned_to_user_id: null, created_at: iso(60), updated_at: iso(30),
}));

const ok = (data: unknown) => NextResponse.json({ success: true, data });
const page = (items: unknown[]) =>
  NextResponse.json({
    success: true, data: items,
    meta: { total: items.length, page: 1, page_size: 50, total_pages: 1 },
  });

/** Returns a sample response for a proxied backend path, or null if the path has no preview fixture. */
// ---------------------------------------------------------------- WhatsApp (preview only)
const waIntegration = {
  connected: true, status: "connected", enabled: true, mode: "coexistence",
  business_account_id: "100000000000001", phone_number_id: "200000000000002",
  display_phone_number: "+91 90000 12345", verified_name: "Indian College", quality_rating: "GREEN",
  platform_type: "CLOUD_API", connected_at: iso(60 * 24 * 2), history_sync_requested: true,
  settings: {
    chatbot_enabled: true, pause_bot_on_app_reply: true, allow_inferred_followup: false,
    post_call_shares: {
      location: { template_name: "campus_location", language: "en", header: { type: "location", latitude: 17.4401, longitude: 78.3489, name: "Main campus, Madhapur" } },
      brochure: { template_name: "brochure_share", language: "en", header: { type: "document", url: "https://example.com/brochure.pdf" } },
    },
  },
};
const waConversations = [
  { id: "wc-1", contact_phone: "+919876543210", contact_name: "Ravi Kumar", lead_id: "lead-1", status: "active", bot_enabled: true, unread_count: 2,
    last_message_at: iso(3), last_message_preview: "What is the fee for NEET repeater batch?", last_inbound_at: iso(3), window_open: true, opted_out: false },
  { id: "wc-2", contact_phone: "+919123456780", contact_name: "Sneha Reddy", lead_id: null, status: "needs_human", bot_enabled: false, unread_count: 1,
    last_message_at: iso(25), last_message_preview: "Can I talk to a counsellor?", last_inbound_at: iso(25), window_open: true, opted_out: false },
  { id: "wc-3", contact_phone: "+919000011111", contact_name: "Arjun", lead_id: null, status: "resolved", bot_enabled: true, unread_count: 0,
    last_message_at: iso(60 * 30), last_message_preview: "Thank you!", last_inbound_at: iso(60 * 30), window_open: false, opted_out: false },
];
const waMessages: Record<string, unknown[]> = {
  "wc-1": [
    { id: "m1", direction: "inbound", sender: "customer", message_type: "text", body: "Hi, is admission open for NEET repeater?", status: "received", failure_reason: null, created_at: iso(9) },
    { id: "m2", direction: "outbound", sender: "bot", message_type: "text", body: "Yes! The NEET Repeater batch starts on *2 December*. Morning 7:00–12:30 or evening 2:00–7:30. Would you like the fee details?", status: "read", failure_reason: null, created_at: iso(8), sources: ["Repeater Batch Timings"] },
    { id: "m3", direction: "inbound", sender: "customer", message_type: "text", body: "What is the fee for NEET repeater batch?", status: "received", failure_reason: null, created_at: iso(3) },
  ],
  "wc-2": [
    { id: "m4", direction: "inbound", sender: "customer", message_type: "text", body: "Can I talk to a counsellor?", status: "received", failure_reason: null, created_at: iso(25) },
    { id: "m5", direction: "outbound", sender: "bot", message_type: "text", body: "Sure, I've asked our counsellor to take over this chat. They'll reply here shortly.", status: "delivered", failure_reason: null, created_at: iso(25) },
  ],
  "wc-3": [
    { id: "m6", direction: "echo", sender: "business_app", message_type: "text", body: "Your seat is confirmed, see you Monday.", status: "read", failure_reason: null, created_at: iso(60 * 31) },
    { id: "m7", direction: "inbound", sender: "customer", message_type: "text", body: "Thank you!", status: "received", failure_reason: null, created_at: iso(60 * 30) },
  ],
};
const waTemplates = [
  { id: "t1", name: "admission_offer_2026", category: "MARKETING", status: "APPROVED", language: "en",
    components: [{ type: "BODY", text: "Hi {{1}}, admissions for {{2}} are open. Reply to talk to our counsellor." }] },
  { id: "t2", name: "campus_location", category: "UTILITY", status: "APPROVED", language: "en",
    components: [{ type: "HEADER", format: "LOCATION" }, { type: "BODY", text: "Here is our campus location. See you soon!" }] },
  { id: "t3", name: "brochure_share", category: "UTILITY", status: "PENDING", language: "en",
    components: [{ type: "HEADER", format: "DOCUMENT" }, { type: "BODY", text: "Here is the brochure you asked for." }] },
];
const waCampaigns = [
  { id: "cp-1", name: "NEET repeater – November", template_name: "admission_offer_2026", template_language: "en", status: "completed",
    consent_confirmed: true, audience: { source: "leads" }, variable_mapping: { "1": "{name}", "2": "{course}" }, header: {},
    total_recipients: 142, sent_count: 136, delivered_count: 131, read_count: 98, replied_count: 23, failed_count: 2, skipped_count: 4,
    created_at: iso(60 * 24 * 3), started_at: iso(60 * 24 * 3), completed_at: iso(60 * 24 * 3 - 20) },
  { id: "cp-2", name: "JEE crash course", template_name: "admission_offer_2026", template_language: "en", status: "draft",
    consent_confirmed: true, audience: { source: "csv" }, variable_mapping: { "1": "{name}", "2": "JEE crash course" }, header: {},
    total_recipients: 58, sent_count: 0, delivered_count: 0, read_count: 0, replied_count: 0, failed_count: 0, skipped_count: 1,
    created_at: iso(90), started_at: null, completed_at: null },
];

// ---------------------------------------------------------------- Credits (preview only)
const creditTxs = [
  { id: "ct1", type: "call_charge", amount_rupees: -10, balance_after_rupees: 82, minutes: 2, rate_rupees: 5, call_id: "call-1", description: "Call: 2 min × ₹5", created_at: iso(12) },
  { id: "ct2", type: "call_charge", amount_rupees: -5, balance_after_rupees: 92, minutes: 1, rate_rupees: 5, call_id: "call-2", description: "Call: 1 min × ₹5", created_at: iso(55) },
  { id: "ct3", type: "call_charge", amount_rupees: -15, balance_after_rupees: 97, minutes: 3, rate_rupees: 5, call_id: "call-3", description: "Call: 3 min × ₹5", created_at: iso(180) },
  { id: "ct4", type: "topup", amount_rupees: 100, balance_after_rupees: 112, minutes: null, rate_rupees: null, call_id: null, description: "Online payment ₹100", created_at: iso(60 * 24) },
  { id: "ct5", type: "adjustment", amount_rupees: 12, balance_after_rupees: 12, minutes: null, rate_rupees: null, call_id: null, description: "Opening balance", created_at: iso(60 * 48) },
];
function previewCredits(rest: string, method: string): NextResponse | null {
  if (rest === "" && method === "GET")
    return ok({
      balance_paise: 8200, balance_rupees: 82, plan: "standard", rate_rupees: 5, overdraft_limit_rupees: 20, low_balance_rupees: 100,
      is_low: true, is_negative: false, is_blocked: false, enforcement_enabled: false, minutes_left: 20,
      rates: { standard_rupees: 5, premium_rupees: 7 }, this_month: { spent_rupees: 30, minutes: 6 },
      online_payments_enabled: true, razorpay_key_id: "rzp_test_preview", topup_limits_rupees: { min: 100, max: 100000 },
      alerts: { alert_below_rupees: 100, email: "", whatsapp: "", email_on: true, whatsapp_on: true, email_default: "admissions@indiancollege.in", whatsapp_default: "+919000012345", email_ready: false, whatsapp_ready: false, last_alert: "low", last_alert_at: iso(12) },
    });
  if (rest === "transactions" && method === "GET") return ok(creditTxs);
  if (rest === "alerts/test") return ok({ level: "low", email: "Email is not set up on the server", whatsapp: "WhatsApp alerts are not set up on the server" });
  if (rest === "orders") return ok({ order_id: "order_preview", amount_paise: 100000, currency: "INR", key_id: "rzp_test_preview", name: "Callwise AI", description: "Preview", organization_name: "Indian College" });
  return ok({ preview: true });
}

// ---------------------------------------------------------------- Outbound lists (preview only)
const obList = {
  id: "ol-1", name: "B.Tech enquiries – November", purpose: "They asked about B.Tech admissions. Tell them admissions are open and offer fee details.",
  status: "active", total_rows: 6, scheduled: 4, skipped: 2, start_at: null, created_at: iso(40),
  progress: { waiting: 1, calling: 1, done: 1, not_reached: 1, cancelled: 0 },
};
function previewOutbound(rest: string, method: string): NextResponse | null {
  if (rest === "status") return ok({ calling_on: false, calling_hours: { start: "09:00", end: "19:00", days: [1, 2, 3, 4, 5, 6], timezone: "Asia/Kolkata" }, calls_at_once: 2, max_rows: 1000, tries_per_person: 2 });
  if (rest === "lists" && method === "GET") return ok([obList]);
  if (rest === "lists/ol-1")
    return ok({
      ...obList,
      people: [
        { name: "Ravi Kumar", phone: "+919876543210", status: "Done", tries: 1, max_tries: 2, next_try_at: null, last_result: "completed", row: 1 },
        { name: "Sita Reddy", phone: "+919000000002", status: "Calling", tries: 1, max_tries: 2, next_try_at: null, last_result: null, row: 2 },
        { name: "Arjun", phone: "+919000000004", status: "Not reached", tries: 2, max_tries: 2, next_try_at: null, last_result: "no_answer", row: 4 },
        { name: "Lakshmi", phone: "+919000000006", status: "Waiting", tries: 0, max_tries: 2, next_try_at: iso(-30), last_result: null, row: 6 },
      ],
      skipped_people: [{ row: 3, name: "Kiran", phone_last4: "0003", reason: "Asked not to be called" }, { row: 5, name: "", phone_last4: "0005", reason: "Name missing" }],
    });
  if (rest === "lists" && method === "POST") return NextResponse.json({ success: true, data: obList, message: "4 people will be called." });
  return ok({ preview: true });
}

function previewWhatsApp(rest: string, method: string): NextResponse | null {
  if (!rest.startsWith("whatsapp")) return null;
  const r = rest.replace(/^whatsapp\/?/, "");
  if (r === "onboarding/config") return ok({ app_id: "preview", config_id: "preview", graph_version: "v21.0", configured: true, integration: waIntegration });
  if (r === "settings") return ok(waIntegration);
  if (r === "conversations" && method === "GET") return ok(waConversations);
  const msgs = r.match(/^conversations\/([^/]+)\/messages$/);
  if (msgs) return ok({ conversation: waConversations.find((c) => c.id === msgs[1]) || waConversations[0], messages: waMessages[msgs[1]] || [] });
  if (r === "templates" && method === "GET") return ok(waTemplates);
  if (r === "campaigns" && method === "GET") return ok(waCampaigns);
  if (r === "campaigns/preview-audience") return ok({ matched: 61, sendable: 57, opted_out: 2, invalid: 1, duplicates: 1, cap: 5000 });
  if (r === "opt-outs" && method === "GET") return ok([{ phone: "+919999900000", reason: "customer_stop", created_at: iso(60 * 24) }]);
  if (r === "templates/sync") return ok({ synced: 3 });
  if (method !== "GET") return ok({ preview: true });
  return null;
}

export function previewBackendResponse(path: string, method: string): NextResponse | null {
  const p = path.replace(/^(?:api\/v1|v1)\/?/, "").replace(/\/+$/, "");
  const wa = p.match(/^organizations\/[^/]+\/(whatsapp.*)$/);
  if (wa) return previewWhatsApp(wa[1], method);
  const ob = p.match(/^organizations\/[^/]+\/outbound\/(.*)$/);
  if (ob) return previewOutbound(ob[1], method);
  const cr = p.match(/^organizations\/[^/]+\/credits(?:\/(.*))?$/);
  if (cr) return previewCredits(cr[1] || "", method);
  if (method === "POST" && p.endsWith("knowledge/search")) {
    return ok([
      { chunk_id: "c1", document_id: "kb-2", document_title: "Repeater Batch Timings", category: "admissions", score: 0.91,
        content: "NEET Repeater batch starts on 2 December. Morning batch 7:00–12:30, evening batch 2:00–7:30. Weekly tests every Sunday." },
      { chunk_id: "c2", document_id: "kb-1", document_title: "JEE & NEET Course Catalogue 2026", category: "courses", score: 0.78,
        content: "Long-term JEE (2 years), NEET Repeater (1 year), crash courses in March. Study material and test series included." },
    ]);
  }
  if (method !== "GET") return ok({ preview: true, message: "Preview mode: changes are not saved." });

  if (p === "me") return ok(previewUser);
  if (p === "did-directory")
    return ok({
      numbers: [
        { phone_id: "pn-0001", number: "+91 40418 93649", organization_id: ORG_ID, organization_name: "Indian College, Hyderabad", plan: "standard", plan_source: "organization", agent_id: "agent-maya", agent_name: "Maya — Admissions Counselor", voice: "roopa", status: "active", assignment_active: true, knowledge_document_ids: [], can_edit: true },
      ],
      organizations: [
        {
          id: ORG_ID, name: "Indian College, Hyderabad", role: "owner", plan: "standard",
          agents: process.env.UI_PREVIEW_NO_AGENTS === "true" ? [] : [{ id: "agent-maya", name: "Maya — Admissions Counselor", is_active: true }],
          knowledge: [],
        },
      ],
      voice_labels: { standard: "Sarvam · Ritu (bulbul:v3) · English, Hindi, Telugu", premium: "ElevenLabs · English, Hindi  |  Sarvam · Telugu" },
      available: [
        { number: "04045900111", plan: "standard", voice: "Sarvam · Ritu (bulbul:v3) · English, Hindi, Telugu" },
        { number: "04045900222", plan: "standard", voice: "Sarvam · Ritu (bulbul:v3) · English, Hindi, Telugu" },
        { number: "04045900333", plan: "premium", voice: "ElevenLabs · English, Hindi  |  Sarvam · Telugu" },
      ],
      can_add_any_number: false,
    });
  if (p === "organizations") return ok([{ id: ORG_ID, name: "Indian College, Hyderabad", slug: "indian-college", institution_type: "coaching" }]);

  const m = p.match(/^organizations\/[^/]+(?:\/(.*))?$/);
  if (!m) return null;
  const rest = m[1] || "";

  if (rest === "") return ok({ id: ORG_ID, name: "Indian College, Hyderabad", slug: "indian-college", institution_type: "coaching" });
  if (rest === "calls") return page(calls);
  const callDetail = rest.match(/^calls\/([^/]+)$/);
  if (callDetail) {
    const call = calls.find((c) => c.id === callDetail[1]);
    return call ? ok({ ...call, transcripts: transcriptsFor(call.id) }) : null;
  }
  if (rest === "agents") return page(agents);
  if (rest === "agents/voices")
    return ok([
      ["ishita", "Ishita", "Female", "en-IN", "Pan-Indian", "Warm & Reassuring", "Primary English"],
      ["neha", "Neha", "Female", "te-IN", "Coastal Andhra & Telangana", "Conversational Friendly", "Primary Telugu"],
      ["roopa", "Roopa", "Female", "te-IN", "Hyderabad", "Calm", "Telugu"],
      ["pooja", "Pooja", "Female", "hi-IN", "North Indian", "Bright", "Primary Hindi"],
      ["ritu", "Ritu", "Female", "hi-IN", "Delhi", "Clear", "Hindi"],
      ["mohit", "Mohit", "Male", "hi-IN", "North Indian", "Confident", "Hindi"],
      ["varun", "Varun", "Male", "en-IN", "Pan-Indian", "Deep & Steady", "English"],
      ["aditya", "Aditya", "Male", "en-IN", "Bengaluru", "Friendly", "English"],
    ].map(([id, name, gender, language, accent, tone, tag]) => ({
      id, name, gender, language, accent, tone, tag, sample_text: `Hello! I am ${name}. How can I help you today?`,
      recommended_for: "General", provider: "sarvam", model: "bulbul:v3",
    })));
  const agent = rest.match(/^agents\/([^/]+)$/);
  if (agent) return ok(agents.find((a) => a.id === agent[1]) || agents[0]);
  if (rest.match(/^agents\/[^/]+\/config$/)) return ok(agents[0].config);
  if (rest === "knowledge") return page(knowledge);
  if (rest === "leads") return page(leads);
  if (rest.startsWith("usage/summary"))
    return ok({
      organization_id: ORG_ID, from_date: iso(60 * 24 * 30), to_date: iso(0), total_voice_minutes: 412.6,
      total_calls_count: 286, total_cost_inr: 3712.4, by_metric: { voice_minutes: 412.6, llm_tokens: 1_240_000, tts_chars: 318_000 },
    });
  if (rest === "phone-numbers/outbound-status") return ok({ outbound_enabled: false, reason: "Exotel trial account" });
  if (rest === "handoff/config")
    return ok({
      organization_id: ORG_ID, active_method: "direct_counselor", enabled: true, publication_status: "published", config_version: 3,
      ring_timeout_seconds: 25, fallback_action: "ai_announcement", fallback_message: "",
      direct_counselor: { id: "hc-1", name: "Priya (Admissions)", phone_number: "+919876500011", department: "Admissions", verification_status: "verified", active: true },
      counselor_group: null, all_counselors: [],
    });
  if (rest.startsWith("handoff/history"))
    return ok([{ id: "hh-1", call_id: "call-0001", handoff_method: "direct_counselor", counselor_name: "Priya (Admissions)", destination_phone_number: "+919876500011", status: "completed", duration_seconds: 142, routing_attempts_count: 1, answered_counselor_name: "Priya (Admissions)", created_at: new Date(Date.now() - 3 * 3600e3).toISOString() }]);
  if (rest === "callback-stats") return ok({ total_scheduled: 2, total_completed: 1, total_exhausted: 0, total_canceled: 0, pending_due: 1, in_progress: 0, customer_requested: 3, missed_call_triggered: 0, answer_rate_pct: 100 });
  if (rest === "callbacks")
    return page([
      { id: "cb-1", organization_id: ORG_ID, call_id: "call-0002", destination_phone: "+918121162331", callback_reason: "customer_requested", consent_source: "call", status: "scheduled", requested_time: new Date(Date.now() + 2 * 3600e3).toISOString(), scheduled_at: new Date().toISOString(), next_attempt_at: new Date(Date.now() + 2 * 3600e3).toISOString(), attempt_count: 0, max_attempts: 2 },
      { id: "cb-2", organization_id: ORG_ID, call_id: "call-0003", destination_phone: "+918121165612", callback_reason: "customer_requested", consent_source: "call", status: "completed", requested_time: null, scheduled_at: new Date(Date.now() - 86400e3).toISOString(), next_attempt_at: new Date(Date.now() - 86400e3).toISOString(), attempt_count: 1, max_attempts: 2 },
    ]);
  if (rest === "phone-numbers") return page([{ id: "pn-0001", phone_number: "+91 40418 93649", provider: "exotel", agent_id: "agent-maya", status: "active" }]);
  return page([]);
}
