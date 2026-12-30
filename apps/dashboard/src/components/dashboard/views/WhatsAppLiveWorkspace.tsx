"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import Link from "next/link";
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  FileText,
  Layers,
  Loader2,
  Megaphone,
  MessageSquare,
  Pause,
  Play,
  Plus,
  QrCode,
  RefreshCw,
  Search,
  Send,
  Settings as SettingsIcon,
  ShieldCheck,
  Smartphone,
  UserCheck,
  X,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { soundSynth } from "@/lib/audio-synth";
import { ENV } from "@/lib/config/env";
import { useAuth } from "@/context/AuthContext";
import {
  whatsappApi,
  type WaAudiencePreview,
  type WaCampaign,
  type WaConversation,
  type WaIntegration,
  type WaMessage,
  type WaOnboardingConfig,
  type WaTemplate,
} from "@/lib/api/whatsappApi";

type Tab = "overview" | "inbox" | "templates" | "campaigns" | "settings";

// ---------------------------------------------------------------------------
// Facebook JS SDK (Embedded Signup with WhatsApp Business app coexistence)
// ---------------------------------------------------------------------------
interface FBLoginResponse {
  authResponse?: { code?: string } | null;
  status?: string;
}
interface FBSdk {
  init: (o: Record<string, unknown>) => void;
  login: (cb: (r: FBLoginResponse) => void, o: Record<string, unknown>) => void;
}
declare global {
  interface Window {
    FB?: FBSdk;
    fbAsyncInit?: () => void;
  }
}

function loadFacebookSdk(appId: string, version: string): Promise<FBSdk> {
  return new Promise((resolve, reject) => {
    if (window.FB) {
      resolve(window.FB);
      return;
    }
    window.fbAsyncInit = () => {
      window.FB!.init({ appId, autoLogAppEvents: true, xfbml: false, version });
      resolve(window.FB!);
    };
    const s = document.createElement("script");
    s.src = "https://connect.facebook.net/en_US/sdk.js";
    s.async = true;
    s.defer = true;
    s.crossOrigin = "anonymous";
    s.onerror = () => reject(new Error("Could not load Facebook SDK"));
    document.body.appendChild(s);
  });
}

const click = () => {
  try { soundSynth.play("click"); } catch {}
};

function orgIdFromStorage(): string {
  if (typeof window === "undefined") return "";
  try {
    return localStorage.getItem(ENV.ORG_ID_KEY) || "";
  } catch {
    return "";
  }
}

function timeAgo(iso: string | null): string {
  if (!iso) return "";
  const diff = (Date.now() - new Date(iso).getTime()) / 1000;
  if (diff < 60) return "now";
  if (diff < 3600) return `${Math.floor(diff / 60)}m`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h`;
  return new Date(iso).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : "Something went wrong";
}

const card = "bg-white border border-[#E9E1D4] rounded-xl shadow-xs";
const btnPrimary =
  "inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold text-white bg-[#283A50] hover:bg-[#1E2C3D] rounded-lg transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed";
const btnSecondary =
  "inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium text-[#283A50] bg-white border border-[#E9E1D4] hover:bg-[#FAF5E9] rounded-lg transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed";
const input =
  "w-full px-3 py-1.5 text-xs bg-[#FAF5E9]/50 border border-[#E9E1D4] rounded-lg text-[#283A50] focus:outline-none focus:bg-white focus:border-[#283A50]";
const label = "text-[11px] font-semibold text-[#283A50]";

function Pill({ tone, children }: { tone: "green" | "amber" | "grey" | "red" | "navy"; children: React.ReactNode }) {
  const tones = {
    green: "bg-[#EAF2ED] text-[#3B6655] border-[#B8D5C5]",
    amber: "bg-[#FDF6EB] text-[#8C6228] border-[#ECCB9C]",
    grey: "bg-[#FAF5E9] text-[#707684] border-[#E9E1D4]",
    red: "bg-[#FBEDEC] text-[#9B3B32] border-[#E8C1BC]",
    navy: "bg-[#283A50] text-white border-[#283A50]",
  };
  return <span className={`text-[10px] px-1.5 py-0.5 rounded border font-semibold whitespace-nowrap ${tones[tone]}`}>{children}</span>;
}

function templateTone(status: string): "green" | "amber" | "red" | "grey" {
  if (status === "APPROVED") return "green";
  if (status === "PENDING" || status === "IN_APPEAL") return "amber";
  if (status === "REJECTED" || status === "DISABLED") return "red";
  return "grey";
}

function templateBody(t: WaTemplate): string {
  const b = t.components.find((c) => String(c.type).toUpperCase() === "BODY");
  return (b?.text as string) || "";
}

function countVars(text: string): number {
  return new Set(Array.from(text.matchAll(/\{\{(\d+)\}\}/g)).map((m) => m[1])).size;
}

// ===========================================================================
const noopSubscribe = () => () => {};
const TABS: Tab[] = ["overview", "inbox", "templates", "campaigns", "settings"];

function tabFromUrl(): Tab {
  try {
    const t = new URLSearchParams(window.location.search).get("tab") as Tab | null;
    return t && TABS.includes(t) ? t : "overview";
  } catch {
    return "overview";
  }
}

export default function WhatsAppLiveWorkspace() {
  // Browser-only values are read after hydration so server and client render the same first frame.
  const mounted = useSyncExternalStore(noopSubscribe, () => true, () => false);
  const { activeOrg, isLoading: authLoading } = useAuth();
  const orgId = activeOrg?.organization_id || (mounted ? orgIdFromStorage() : "");
  const [tabChoice, setTab] = useState<Tab | null>(null);
  const tab: Tab = tabChoice ?? (mounted ? tabFromUrl() : "overview");
  const [config, setConfig] = useState<WaOnboardingConfig | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const [toast, setToast] = useState<{ text: string; error?: boolean } | null>(null);

  const showToast = useCallback((text: string, error = false) => {
    if (!error) {
      try { soundSynth.play("confirm"); } catch {}
    }
    setToast({ text, error });
    setTimeout(() => setToast(null), 4500);
  }, []);

  const integration: WaIntegration = config?.integration || { connected: false, status: "disconnected" };
  const loading = !mounted || (authLoading && !orgId) || (Boolean(orgId) && !config && !loadFailed);
  const reload = useCallback(() => setReloadKey((k) => k + 1), []);

  useEffect(() => {
    if (!orgId) return;
    let alive = true;
    whatsappApi
      .onboardingConfig(orgId)
      .then((c) => { if (alive) setConfig(c); })
      .catch((e) => { if (alive) { setLoadFailed(true); showToast(errText(e), true); } });
    return () => { alive = false; };
  }, [orgId, reloadKey, showToast]);

  const tabs: Array<{ id: Tab; label: string; icon: LucideIcon }> = [
    { id: "overview", label: "Connect", icon: Layers },
    { id: "inbox", label: "Inbox", icon: MessageSquare },
    { id: "templates", label: "Templates", icon: FileText },
    { id: "campaigns", label: "Campaigns", icon: Megaphone },
    { id: "settings", label: "Settings", icon: SettingsIcon },
  ];

  return (
    <div className="space-y-5 font-sans text-[#283A50] pb-16">
      {toast && (
        <div
          role="status"
          className={`fixed bottom-6 right-6 z-50 text-white text-xs px-4 py-2.5 rounded-lg shadow-md flex items-center gap-2 max-w-sm ${
            toast.error ? "bg-[#9B3B32]" : "bg-[#283A50]"
          }`}
        >
          {toast.error ? <AlertTriangle className="w-4 h-4 shrink-0" /> : <CheckCircle2 className="w-4 h-4 text-[#C4A5E8] shrink-0" />}
          <span>{toast.text}</span>
        </div>
      )}

      {/* Header */}
      <div className={`${card} p-5 space-y-4`}>
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-3 border-b border-[#E9E1D4]">
          <div className="space-y-1">
            <div className="flex items-center gap-2 flex-wrap">
              <Link href="/dashboard" className="text-xs font-medium text-[#707684] hover:text-[#283A50] transition-colors">
                Dashboard
              </Link>
              <span className="text-[#E9E1D4]">/</span>
              <span className="text-xs font-semibold text-[#283A50]">WhatsApp</span>
              {integration.connected ? <Pill tone="green">Connected</Pill> : <Pill tone="grey">Not connected</Pill>}
            </div>
            <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-[#283A50]">WhatsApp AI Messaging</h1>
          </div>
          {integration.connected && (
            <div className="flex items-center gap-2 text-xs bg-[#FAF5E9] border border-[#E9E1D4] px-3 py-1.5 rounded-lg self-start sm:self-center">
              <span className="w-2 h-2 rounded-full bg-[#3B6655]" />
              <span className="text-[#707684]">Number:</span>
              <strong className="text-[#283A50] font-mono">{integration.display_phone_number}</strong>
              {integration.quality_rating && (
                <span className="text-[10px] text-[#707684] bg-white border border-[#E9E1D4] px-1.5 py-0.5 rounded">
                  Quality {integration.quality_rating}
                </span>
              )}
            </div>
          )}
        </div>
        <div className="flex items-center gap-1 border-b border-[#E9E1D4] overflow-x-auto pb-px">
          {tabs.map((t) => {
            const Icon = t.icon;
            const active = tab === t.id;
            return (
              <button
                key={t.id}
                type="button"
                onClick={() => { click(); setTab(t.id); }}
                className={`flex items-center gap-2 px-4 py-2.5 text-xs font-semibold border-b-2 transition-colors whitespace-nowrap cursor-pointer ${
                  active ? "border-[#283A50] text-[#283A50] bg-[#FAF5E9]/50" : "border-transparent text-[#707684] hover:text-[#283A50] hover:bg-[#FAF5E9]/30"
                }`}
              >
                <Icon className={`w-3.5 h-3.5 ${active ? "text-[#283A50]" : "text-[#707684]"}`} />
                <span>{t.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {loading ? (
        <div className={`${card} p-12 flex items-center justify-center text-xs text-[#707684] gap-2`}>
          <Loader2 className="w-4 h-4 animate-spin" /> Loading WhatsApp workspace…
        </div>
      ) : !orgId ? (
        <div className={`${card} p-8 text-center text-xs text-[#707684]`}>Sign in to an organization to use WhatsApp.</div>
      ) : (
        <>
          {tab === "overview" && (
            <ConnectPanel orgId={orgId} config={config} onChanged={reload} showToast={showToast} goTo={setTab} />
          )}
          {tab === "inbox" && <InboxPanel orgId={orgId} connected={integration.connected} showToast={showToast} />}
          {tab === "templates" && <TemplatesPanel orgId={orgId} connected={integration.connected} showToast={showToast} />}
          {tab === "campaigns" && <CampaignsPanel orgId={orgId} connected={integration.connected} showToast={showToast} />}
          {tab === "settings" && (
            <SettingsPanel orgId={orgId} integration={integration} onChanged={reload} showToast={showToast} />
          )}
        </>
      )}
    </div>
  );
}

type ToastFn = (text: string, error?: boolean) => void;

// ===========================================================================
// Connect (Embedded Signup, coexistence)
// ===========================================================================
function ConnectPanel({
  orgId, config, onChanged, showToast, goTo,
}: { orgId: string; config: WaOnboardingConfig | null; onChanged: () => void; showToast: ToastFn; goTo: (t: Tab) => void }) {
  const [busy, setBusy] = useState(false);
  const [shareHistory, setShareHistory] = useState(true);
  const signup = useRef<{ code?: string; waba_id?: string; phone_number_id?: string; done?: boolean }>({});
  const integration = config?.integration;

  const tryComplete = useCallback(async () => {
    const s = signup.current;
    if (s.done || !s.code || !s.waba_id || !s.phone_number_id) return;
    s.done = true;
    try {
      await whatsappApi.completeOnboarding(orgId, { code: s.code, waba_id: s.waba_id, phone_number_id: s.phone_number_id, share_history: shareHistory });
      showToast("WhatsApp connected. Your team can keep using the WhatsApp Business app.");
      onChanged();
    } catch (e) {
      showToast(errText(e), true);
    } finally {
      setBusy(false);
    }
  }, [orgId, shareHistory, showToast, onChanged]);

  useEffect(() => {
    const onMessage = (event: MessageEvent) => {
      if (!/^https:\/\/([a-z0-9-]+\.)?facebook\.com$/.test(event.origin)) return;
      try {
        const data = typeof event.data === "string" ? JSON.parse(event.data) : event.data;
        if (data?.type !== "WA_EMBEDDED_SIGNUP") return;
        if (String(data.event).startsWith("FINISH")) {
          signup.current.waba_id = data.data?.waba_id;
          signup.current.phone_number_id = data.data?.phone_number_id;
          tryComplete();
        } else if (data.event === "CANCEL") {
          setBusy(false);
          showToast(data.data?.current_step ? `Signup closed at step: ${data.data.current_step}` : "Signup cancelled", true);
        } else if (data.event === "ERROR") {
          setBusy(false);
          showToast(data.data?.error_message || "Meta signup error", true);
        }
      } catch {}
    };
    window.addEventListener("message", onMessage);
    return () => window.removeEventListener("message", onMessage);
  }, [tryComplete, showToast]);

  const startSignup = async () => {
    if (!config?.configured) return;
    click();
    setBusy(true);
    signup.current = {};
    try {
      const FB = await loadFacebookSdk(config.app_id, config.graph_version);
      FB.login(
        (resp) => {
          if (resp.authResponse?.code) {
            signup.current.code = resp.authResponse.code;
            tryComplete();
          } else {
            setBusy(false);
          }
        },
        {
          config_id: config.config_id,
          response_type: "code",
          override_default_response_type: true,
          extras: { setup: {}, featureType: "whatsapp_business_app_onboarding", sessionInfoVersion: "3" },
        },
      );
    } catch (e) {
      setBusy(false);
      showToast(errText(e), true);
    }
  };

  const disconnect = async () => {
    if (!window.confirm("Disconnect WhatsApp from Callwise? The chatbot and campaigns stop. Your WhatsApp Business app keeps working.")) return;
    try {
      await whatsappApi.disconnect(orgId);
      showToast("WhatsApp disconnected.");
      onChanged();
    } catch (e) {
      showToast(errText(e), true);
    }
  };

  if (integration?.connected) {
    return (
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
        <div className={`${card} p-5 lg:col-span-2 space-y-4`}>
          <div className="flex items-start gap-3">
            <div className="w-10 h-10 rounded-lg bg-[#EAF2ED] text-[#3B6655] flex items-center justify-center shrink-0">
              <ShieldCheck className="w-5 h-5" />
            </div>
            <div className="space-y-1">
              <h2 className="text-sm font-bold">{integration.verified_name || "WhatsApp Business"} is connected</h2>
              <p className="text-xs text-[#707684] leading-relaxed">
                Customers message <strong className="font-mono text-[#283A50]">{integration.display_phone_number}</strong> as usual. Your agent answers from
                your knowledge base, and your team can still reply from the WhatsApp Business app on the phone.
              </p>
            </div>
          </div>
          <dl className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
            {[
              ["Mode", integration.mode === "coexistence" ? "App + API" : "Cloud API"],
              ["Quality", integration.quality_rating || "—"],
              ["Chatbot", integration.settings?.chatbot_enabled === false ? "Off" : "On"],
              ["Chat history", integration.history_sync_requested ? "Importing" : "Not shared"],
            ].map(([k, v]) => (
              <div key={k} className="p-3 rounded-lg bg-[#FAF5E9]/60 border border-[#E9E1D4]">
                <dt className="text-[10px] uppercase tracking-wide text-[#707684] font-semibold">{k}</dt>
                <dd className="font-bold mt-0.5">{v}</dd>
              </div>
            ))}
          </dl>
          <div className="flex flex-wrap gap-2">
            <button type="button" className={btnPrimary} onClick={() => goTo("inbox")}>
              <MessageSquare className="w-3.5 h-3.5" /> Open inbox
            </button>
            <button type="button" className={btnSecondary} onClick={() => goTo("campaigns")}>
              <Megaphone className="w-3.5 h-3.5" /> New campaign
            </button>
            <button type="button" className={`${btnSecondary} text-[#9B3B32]`} onClick={disconnect}>
              Disconnect
            </button>
          </div>
        </div>
        <div className={`${card} p-5 space-y-2 text-xs text-[#707684] leading-relaxed`}>
          <h3 className="text-sm font-bold text-[#283A50]">Good to know</h3>
          <p>Free-form replies work for 24 hours after the customer&apos;s last message. After that, send an approved template.</p>
          <p>When someone on your team replies from the phone app, Your agent pauses for that chat so you don&apos;t both answer.</p>
          <p>Customers who reply STOP are never sent campaigns again.</p>
        </div>
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
      <div className={`${card} p-6 lg:col-span-2 space-y-5`}>
        <div className="space-y-1">
          <h2 className="text-base font-bold">Connect your WhatsApp Business number</h2>
          <p className="text-xs text-[#707684] leading-relaxed">
            Keep using the WhatsApp Business app on your phone. Callwise connects to the same number so Your agent can answer customers from your knowledge
            base, send brochures and locations after calls, and run campaigns.
          </p>
        </div>
        <ol className="space-y-3">
          {[
            { icon: Smartphone, t: "Update WhatsApp Business", d: "The number must be on the WhatsApp Business app (latest version), not personal WhatsApp." },
            { icon: Layers, t: "Click Connect and log in with Facebook", d: "Choose or create your business portfolio in the Meta window." },
            { icon: QrCode, t: "Scan the QR code with the WhatsApp Business app", d: "Pick “Connect existing WhatsApp Business app” and scan with your phone." },
            { icon: CheckCircle2, t: "Done", d: "Your chats keep working on the phone. New messages also appear here." },
          ].map((s, i) => {
            const Icon = s.icon;
            return (
              <li key={s.t} className="flex items-start gap-3">
                <span className="w-7 h-7 rounded-full bg-[#FAF5E9] border border-[#E9E1D4] flex items-center justify-center shrink-0 text-[11px] font-bold">{i + 1}</span>
                <div>
                  <div className="text-xs font-semibold flex items-center gap-1.5"><Icon className="w-3.5 h-3.5 text-[#707684]" />{s.t}</div>
                  <p className="text-[11px] text-[#707684] mt-0.5">{s.d}</p>
                </div>
              </li>
            );
          })}
        </ol>
        <label className="flex items-start gap-2 text-xs cursor-pointer">
          <input type="checkbox" className="mt-0.5 accent-[#283A50]" checked={shareHistory} onChange={(e) => setShareHistory(e.target.checked)} />
          <span>
            <strong>Import my last 6 months of chats</strong>
            <span className="block text-[11px] text-[#707684]">You also confirm this inside the Meta window. You can skip it.</span>
          </span>
        </label>
        {!config?.configured && (
          <div className="p-3 rounded-lg bg-[#FDF6EB] border border-[#ECCB9C] text-[11px] text-[#8C6228] flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 shrink-0" />
            <span>WhatsApp connection isn&apos;t set up on the server yet (Meta app ID, signup configuration and encryption key). Ask your Callwise admin.</span>
          </div>
        )}
        <button type="button" className={btnPrimary} onClick={startSignup} disabled={busy || !config?.configured}>
          {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <QrCode className="w-3.5 h-3.5" />}
          {busy ? "Waiting for Meta…" : "Connect WhatsApp Business"}
        </button>
      </div>
      <div className={`${card} p-5 space-y-3 text-xs text-[#707684] leading-relaxed`}>
        <h3 className="text-sm font-bold text-[#283A50]">What you get</h3>
        {[
          [Bot, "Your agent replies on WhatsApp using the same knowledge base as your voice agent."],
          [UserCheck, "Customers can ask for a person; the chat moves to your team."],
          [FileText, "After a call, send the brochure or campus location automatically."],
          [Megaphone, "Campaigns to opted-in leads with approved templates and STOP opt-out."],
        ].map(([Icon, text]) => {
          const I = Icon as LucideIcon;
          return (
            <p key={text as string} className="flex items-start gap-2">
              <I className="w-4 h-4 text-[#3B6655] shrink-0 mt-0.5" />
              <span>{text as string}</span>
            </p>
          );
        })}
      </div>
    </div>
  );
}

function NotConnected() {
  return (
    <div className={`${card} p-10 text-center text-xs text-[#707684] space-y-2`}>
      <Smartphone className="w-8 h-8 text-[#E9E1D4] mx-auto" />
      <p className="font-semibold text-[#283A50]">Connect WhatsApp first</p>
      <p>Open the Connect tab and link your WhatsApp Business number.</p>
    </div>
  );
}

// ===========================================================================
// Inbox
// ===========================================================================
function InboxPanel({ orgId, connected, showToast }: { orgId: string; connected: boolean; showToast: ToastFn }) {
  const [list, setList] = useState<WaConversation[]>([]);
  const [filter, setFilter] = useState<"" | "active" | "needs_human" | "resolved">("");
  const [q, setQ] = useState("");
  const [selected, setSelected] = useState<string>("");
  const [thread, setThread] = useState<{ conversation: WaConversation; messages: WaMessage[] } | null>(null);
  const [reply, setReply] = useState("");
  const [sending, setSending] = useState(false);
  const [tick, setTick] = useState(0);
  const refresh = () => setTick((t) => t + 1);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let alive = true;
    whatsappApi
      .conversations(orgId, { status: filter || undefined, q: q.trim() || undefined })
      .then((d) => { if (alive) setList(d); })
      .catch((e) => { if (alive) showToast(errText(e), true); });
    return () => { alive = false; };
  }, [orgId, filter, q, tick, showToast]);

  useEffect(() => {
    if (!selected) return;
    let alive = true;
    whatsappApi
      .messages(orgId, selected)
      .then((d) => { if (alive) setThread(d); })
      .catch((e) => { if (alive) showToast(errText(e), true); });
    return () => { alive = false; };
  }, [orgId, selected, tick, showToast]);

  // Light polling so new customer messages and bot replies show up.
  useEffect(() => {
    const t = setInterval(() => setTick((n) => n + 1), 8000);
    return () => clearInterval(t);
  }, []);
  useEffect(() => { bottom.current?.scrollIntoView({ block: "end" }); }, [thread?.messages.length]);

  if (!connected) return <NotConnected />;
  const conv = thread?.conversation;

  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!conv || !reply.trim()) return;
    setSending(true);
    try {
      await whatsappApi.reply(orgId, conv.id, reply.trim());
      setReply("");
      refresh();
    } catch (err) {
      showToast(errText(err), true);
    } finally {
      setSending(false);
    }
  };

  const update = async (body: { bot_enabled?: boolean; status?: string }, msg: string) => {
    if (!conv) return;
    try {
      await whatsappApi.updateConversation(orgId, conv.id, body);
      showToast(msg);
      refresh();
    } catch (err) {
      showToast(errText(err), true);
    }
  };

  const bubble = (m: WaMessage) => {
    const mine = m.direction !== "inbound";
    const who = { customer: "", bot: "Your agent (AI)", staff: "Team", business_app: "Phone app", campaign: "Campaign" }[m.sender];
    return (
      <div key={m.id} className={`flex ${mine ? "justify-end" : "justify-start"}`}>
        <div
          className={`max-w-[80%] rounded-xl px-3 py-2 text-xs leading-relaxed border ${
            mine ? (m.sender === "bot" ? "bg-[#EAF2ED] border-[#B8D5C5]" : "bg-[#283A50] text-white border-[#283A50]") : "bg-white border-[#E9E1D4]"
          }`}
        >
          {who && <div className={`text-[10px] font-semibold mb-0.5 ${mine && m.sender !== "bot" ? "text-white/70" : "text-[#707684]"}`}>{who}</div>}
          <div className="whitespace-pre-wrap break-words">{m.body || `[${m.message_type}]`}</div>
          <div className={`text-[9.5px] mt-1 flex items-center gap-1 ${mine && m.sender !== "bot" ? "text-white/60" : "text-[#707684]"}`}>
            <span>{m.created_at ? new Date(m.created_at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" }) : ""}</span>
            {mine && <span>• {m.status}</span>}
          </div>
          {m.status === "failed" && m.failure_reason && <div className="text-[10px] mt-1 text-[#F3B8B1]">{m.failure_reason}</div>}
          {m.sources && m.sources.length > 0 && (
            <div className="text-[9.5px] mt-1 text-[#3B6655]">From: {m.sources.slice(0, 2).join(", ")}</div>
          )}
        </div>
      </div>
    );
  };

  return (
    <div className={`${card} overflow-hidden`}>
      <div className="grid grid-cols-1 lg:grid-cols-12 min-h-[600px]">
        <div className="lg:col-span-4 border-r border-[#E9E1D4] flex flex-col bg-[#FAF5E9]/20">
          <div className="p-3 border-b border-[#E9E1D4] space-y-2 bg-white">
            <div className="relative">
              <Search className="w-3.5 h-3.5 absolute left-3 top-1/2 -translate-y-1/2 text-[#707684]" />
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name or number" className={`${input} pl-8`} />
            </div>
            <div className="flex items-center gap-1 overflow-x-auto text-[11px] font-medium pt-1">
              {([["", "All"], ["active", "Active"], ["needs_human", "Needs team"], ["resolved", "Resolved"]] as const).map(([id, l]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => { click(); setFilter(id); }}
                  className={`px-2.5 py-1 rounded transition-colors whitespace-nowrap cursor-pointer ${
                    filter === id ? "bg-[#283A50] text-white font-semibold" : "text-[#707684] hover:bg-[#FAF5E9] hover:text-[#283A50]"
                  }`}
                >
                  {l}
                </button>
              ))}
            </div>
          </div>
          <div className="flex-1 overflow-y-auto divide-y divide-[#E9E1D4]/60 max-h-[540px]">
            {list.length === 0 ? (
              <div className="p-8 text-center text-xs text-[#707684] space-y-1">
                <MessageSquare className="w-8 h-8 text-[#E9E1D4] mx-auto" />
                <p className="font-semibold text-[#283A50]">No chats yet</p>
                <p className="text-[11px]">When customers message your WhatsApp number, chats appear here.</p>
              </div>
            ) : (
              list.map((c) => (
                <button
                  key={c.id}
                  type="button"
                  onClick={() => { click(); setSelected(c.id); }}
                  className={`w-full p-3 text-left transition-colors cursor-pointer ${
                    selected === c.id ? "bg-white border-l-3 border-[#283A50]" : "hover:bg-white/80"
                  }`}
                >
                  <div className="flex items-start justify-between gap-1.5">
                    <strong className="text-xs font-bold truncate">{c.contact_name}</strong>
                    <span className="text-[10px] text-[#707684] shrink-0 font-mono">{timeAgo(c.last_message_at)}</span>
                  </div>
                  <div className="text-[10.5px] font-mono text-[#707684] mt-0.5">{c.contact_phone}</div>
                  <p className="text-xs text-[#707684] line-clamp-1 mt-1">{c.last_message_preview}</p>
                  <div className="flex items-center gap-1.5 mt-2 flex-wrap">
                    {c.status === "needs_human" ? <Pill tone="amber">Needs team</Pill> : c.bot_enabled ? <Pill tone="green">Your agent</Pill> : <Pill tone="grey">Team</Pill>}
                    {c.status === "resolved" && <Pill tone="grey">Resolved</Pill>}
                    {c.opted_out && <Pill tone="red">Opted out</Pill>}
                    {c.unread_count > 0 && <Pill tone="navy">{c.unread_count} new</Pill>}
                  </div>
                </button>
              ))
            )}
          </div>
        </div>

        {!conv ? (
          <div className="lg:col-span-8 p-12 text-center text-xs text-[#707684] flex flex-col items-center justify-center gap-2">
            <MessageSquare className="w-8 h-8 text-[#E9E1D4]" />
            <p className="font-semibold text-[#283A50]">Select a chat</p>
          </div>
        ) : (
          <div className="lg:col-span-8 flex flex-col bg-white">
            <div className="p-3.5 border-b border-[#E9E1D4] bg-[#FAF5E9]/30 flex flex-wrap items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <h3 className="text-sm font-bold truncate">{conv.contact_name}</h3>
                  <span className="text-[10px] font-mono text-[#707684] bg-white border border-[#E9E1D4] px-1.5 py-0.5 rounded">{conv.contact_phone}</span>
                </div>
                <div className="text-[11px] text-[#707684] mt-0.5">
                  {conv.window_open ? "Reply window open (24 h)" : "Reply window closed: send a template"}
                </div>
              </div>
              <div className="flex items-center gap-1.5 flex-wrap">
                {conv.bot_enabled ? (
                  <button type="button" className={btnSecondary} onClick={() => update({ bot_enabled: false }, "Your agent paused for this chat")}>
                    <UserCheck className="w-3.5 h-3.5" /> Take over
                  </button>
                ) : (
                  <button type="button" className={btnSecondary} onClick={() => update({ bot_enabled: true }, "Your agent resumed for this chat")}>
                    <Bot className="w-3.5 h-3.5" /> Hand back to Your agent
                  </button>
                )}
                {conv.status !== "resolved" && (
                  <button type="button" className={btnSecondary} onClick={() => update({ status: "resolved" }, "Marked resolved")}>
                    <CheckCircle2 className="w-3.5 h-3.5" /> Resolve
                  </button>
                )}
              </div>
            </div>
            <div className="flex-1 p-4 overflow-y-auto space-y-2.5 bg-[#FAF5E9]/20 max-h-[460px]">
              {thread?.messages.map(bubble)}
              <div ref={bottom} />
            </div>
            <form onSubmit={send} className="p-3 border-t border-[#E9E1D4] flex items-end gap-2">
              <textarea
                value={reply}
                onChange={(e) => setReply(e.target.value)}
                rows={2}
                disabled={!conv.window_open || sending}
                placeholder={conv.window_open ? "Type a reply (Your agent pauses while your team replies)" : "24-hour window closed"}
                className={`${input} resize-none`}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    (e.currentTarget.form as HTMLFormElement | null)?.requestSubmit();
                  }
                }}
              />
              <button type="submit" className={btnPrimary} disabled={!conv.window_open || sending || !reply.trim()}>
                {sending ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Send className="w-3.5 h-3.5" />} Send
              </button>
            </form>
          </div>
        )}
      </div>
    </div>
  );
}

// ===========================================================================
// Templates
// ===========================================================================
function TemplatesPanel({ orgId, connected, showToast }: { orgId: string; connected: boolean; showToast: ToastFn }) {
  const [templates, setTemplates] = useState<WaTemplate[]>([]);
  const [syncing, setSyncing] = useState(false);
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ name: "", category: "MARKETING" as "MARKETING" | "UTILITY", language: "en", body_text: "", examples: "", header_type: "", footer_text: "" });
  const [saving, setSaving] = useState(false);
  const [tick, setTick] = useState(0);
  const load = () => setTick((t) => t + 1);

  useEffect(() => {
    let alive = true;
    whatsappApi
      .templates(orgId)
      .then((d) => { if (alive) setTemplates(d); })
      .catch((e) => { if (alive) showToast(errText(e), true); });
    return () => { alive = false; };
  }, [orgId, tick, showToast]);

  if (!connected) return <NotConnected />;

  const sync = async () => {
    setSyncing(true);
    try {
      const r = await whatsappApi.syncTemplates(orgId);
      showToast(`Synced ${r.synced} templates from Meta.`);
      load();
    } catch (e) {
      showToast(errText(e), true);
    } finally {
      setSyncing(false);
    }
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    try {
      await whatsappApi.createTemplate(orgId, {
        name: form.name.trim().toLowerCase().replace(/[^a-z0-9_]+/g, "_"),
        category: form.category,
        language: form.language,
        body_text: form.body_text,
        body_examples: form.examples.split(",").map((s) => s.trim()).filter(Boolean),
        header_type: (form.header_type || null) as "DOCUMENT" | "LOCATION" | "IMAGE" | null,
        footer_text: form.footer_text || undefined,
      });
      showToast("Template sent to Meta for review.");
      setCreating(false);
      setForm({ ...form, name: "", body_text: "", examples: "" });
      load();
    } catch (err) {
      showToast(errText(err), true);
    } finally {
      setSaving(false);
    }
  };

  const vars = countVars(form.body_text);

  return (
    <div className="space-y-5">
      <div className={`${card} p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3`}>
        <div className="text-xs text-[#707684]">
          Templates are needed to message people who haven&apos;t written to you in the last 24 hours (campaigns, post-call brochure, location).
        </div>
        <div className="flex gap-2 shrink-0">
          <button type="button" className={btnSecondary} onClick={sync} disabled={syncing}>
            <RefreshCw className={`w-3.5 h-3.5 ${syncing ? "animate-spin" : ""}`} /> Sync from Meta
          </button>
          <button type="button" className={btnPrimary} onClick={() => { click(); setCreating(true); }}>
            <Plus className="w-3.5 h-3.5" /> New template
          </button>
        </div>
      </div>

      {creating && (
        <form onSubmit={submit} className={`${card} p-5 space-y-3`}>
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-bold">New template</h3>
            <button type="button" onClick={() => setCreating(false)} className="text-[#707684] hover:text-[#283A50]" aria-label="Close">
              <X className="w-4 h-4" />
            </button>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <label className="space-y-1"><span className={label}>Name</span>
              <input className={input} required value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="admission_offer_2026" />
            </label>
            <label className="space-y-1"><span className={label}>Category</span>
              <select className={input} value={form.category} onChange={(e) => setForm({ ...form, category: e.target.value as "MARKETING" | "UTILITY" })}>
                <option value="MARKETING">Marketing</option>
                <option value="UTILITY">Utility</option>
              </select>
            </label>
            <label className="space-y-1"><span className={label}>Language</span>
              <select className={input} value={form.language} onChange={(e) => setForm({ ...form, language: e.target.value })}>
                <option value="en">English</option>
                <option value="en_US">English (US)</option>
                <option value="hi">Hindi</option>
                <option value="te">Telugu</option>
              </select>
            </label>
          </div>
          <label className="space-y-1 block"><span className={label}>Header</span>
            <select className={input} value={form.header_type} onChange={(e) => setForm({ ...form, header_type: e.target.value })}>
              <option value="">None</option>
              <option value="DOCUMENT">Document (brochure PDF)</option>
              <option value="IMAGE">Image</option>
              <option value="LOCATION">Location (campus map)</option>
            </select>
          </label>
          <label className="space-y-1 block"><span className={label}>Message</span>
            <textarea className={`${input} resize-y`} rows={4} required value={form.body_text} maxLength={1024}
              onChange={(e) => setForm({ ...form, body_text: e.target.value })}
              placeholder="Hi {{1}}, admissions for {{2}} are open. Reply to this message to talk to our counsellor." />
          </label>
          {vars > 0 && (
            <label className="space-y-1 block"><span className={label}>Example values for {vars} variable{vars > 1 ? "s" : ""} (comma separated)</span>
              <input className={input} required value={form.examples} onChange={(e) => setForm({ ...form, examples: e.target.value })} placeholder="Ravi, B.Tech CSE" />
            </label>
          )}
          <label className="space-y-1 block"><span className={label}>Footer (optional)</span>
            <input className={input} maxLength={60} value={form.footer_text} onChange={(e) => setForm({ ...form, footer_text: e.target.value })} placeholder="Reply STOP to unsubscribe" />
          </label>
          {form.category === "MARKETING" && <p className="text-[11px] text-[#707684]">A “Stop” button is added automatically so people can opt out.</p>}
          <button type="submit" className={btnPrimary} disabled={saving}>
            {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />} Submit for review
          </button>
        </form>
      )}

      <div className={`${card} overflow-hidden`}>
        {templates.length === 0 ? (
          <div className="p-10 text-center text-xs text-[#707684] space-y-1">
            <FileText className="w-8 h-8 text-[#E9E1D4] mx-auto" />
            <p className="font-semibold text-[#283A50]">No templates yet</p>
            <p>Click “Sync from Meta” to load existing ones, or create a new one.</p>
          </div>
        ) : (
          <table className="w-full text-xs">
            <thead className="bg-[#FAF5E9]/60 text-[10.5px] uppercase tracking-wide text-[#707684]">
              <tr>
                <th className="text-left font-semibold px-4 py-2.5">Name</th>
                <th className="text-left font-semibold px-4 py-2.5 hidden md:table-cell">Message</th>
                <th className="text-left font-semibold px-4 py-2.5">Category</th>
                <th className="text-left font-semibold px-4 py-2.5">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#E9E1D4]/60">
              {templates.map((t) => (
                <tr key={t.id}>
                  <td className="px-4 py-2.5 font-mono font-semibold">{t.name}<span className="text-[#707684] font-normal"> · {t.language}</span></td>
                  <td className="px-4 py-2.5 text-[#707684] hidden md:table-cell max-w-md"><span className="line-clamp-2">{templateBody(t)}</span></td>
                  <td className="px-4 py-2.5">{t.category}</td>
                  <td className="px-4 py-2.5">
                    <Pill tone={templateTone(t.status)}>{t.status}</Pill>
                    {t.rejected_reason && <div className="text-[10px] text-[#9B3B32] mt-1">{t.rejected_reason}</div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

// ===========================================================================
// Campaigns
// ===========================================================================
const LEAD_STATUSES = ["new", "interested", "highly_interested", "follow_up", "not_interested", "converted"];

function parseCsv(text: string): Array<Record<string, string>> {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  if (lines.length === 0) return [];
  const header = lines[0].toLowerCase().split(",").map((h) => h.trim());
  const hasHeader = header.includes("phone");
  const cols = hasHeader ? header : ["phone", "name"];
  return (hasHeader ? lines.slice(1) : lines).map((l) => {
    const cells = l.split(",").map((c) => c.trim());
    return Object.fromEntries(cols.map((c, i) => [c, cells[i] || ""]));
  }).filter((r) => r.phone);
}

function CampaignsPanel({ orgId, connected, showToast }: { orgId: string; connected: boolean; showToast: ToastFn }) {
  const [campaigns, setCampaigns] = useState<WaCampaign[]>([]);
  const [templates, setTemplates] = useState<WaTemplate[]>([]);
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [templateKey, setTemplateKey] = useState("");
  const [vars, setVars] = useState<Record<string, string>>({});
  const [source, setSource] = useState<"leads" | "csv" | "conversations">("leads");
  const [statuses, setStatuses] = useState<string[]>([]);
  const [csv, setCsv] = useState("");
  const [consent, setConsent] = useState(false);
  const [preview, setPreview] = useState<WaAudiencePreview | null>(null);
  const [saving, setSaving] = useState(false);

  const approved = useMemo(() => templates.filter((t) => t.status === "APPROVED"), [templates]);
  const tmpl = approved.find((t) => `${t.name}|${t.language}` === templateKey);
  const nVars = tmpl ? countVars(templateBody(tmpl)) : 0;

  const audience = useMemo(() => {
    if (source === "csv") return { source, contacts: parseCsv(csv) };
    if (source === "leads") return statuses.length ? { source, statuses } : { source };
    return { source };
  }, [source, csv, statuses]);

  const [tick, setTick] = useState(0);
  const load = () => setTick((t) => t + 1);

  useEffect(() => {
    let alive = true;
    Promise.all([whatsappApi.campaigns(orgId), whatsappApi.templates(orgId)])
      .then(([c, t]) => { if (alive) { setCampaigns(c); setTemplates(t); } })
      .catch((e) => { if (alive) showToast(errText(e), true); });
    return () => { alive = false; };
  }, [orgId, tick, showToast]);

  const anyRunning = campaigns.some((c) => c.status === "running");
  useEffect(() => {
    if (!anyRunning) return;
    const t = setInterval(() => setTick((n) => n + 1), 5000);
    return () => clearInterval(t);
  }, [anyRunning]);

  useEffect(() => {
    if (!creating) return;
    const t = setTimeout(() => {
      whatsappApi.previewAudience(orgId, audience).then(setPreview).catch(() => setPreview(null));
    }, 400);
    return () => clearTimeout(t);
  }, [creating, audience, orgId]);

  if (!connected) return <NotConnected />;

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!tmpl) return;
    setSaving(true);
    try {
      await whatsappApi.createCampaign(orgId, {
        name, template_name: tmpl.name, template_language: tmpl.language,
        variable_mapping: Object.fromEntries(Array.from({ length: nVars }, (_, i) => [String(i + 1), vars[String(i + 1)] || ""])),
        audience, consent_confirmed: consent,
      });
      showToast("Campaign saved as draft. Review it, then press Start.");
      setCreating(false);
      setName(""); setCsv(""); setConsent(false); setVars({});
      load();
    } catch (err) {
      showToast(errText(err), true);
    } finally {
      setSaving(false);
    }
  };

  const act = async (fn: () => Promise<unknown>, msg: string) => {
    try {
      await fn();
      showToast(msg);
      load();
    } catch (err) {
      showToast(errText(err), true);
    }
  };

  const statusTone = (s: WaCampaign["status"]) =>
    s === "running" ? "green" : s === "completed" ? "navy" : s === "paused" ? "amber" : s === "cancelled" ? "red" : "grey";

  return (
    <div className="space-y-5">
      <div className={`${card} p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3`}>
        <div className="text-xs text-[#707684]">
          Send an approved template to leads who agreed to hear from you. People who reply STOP are skipped automatically.
        </div>
        <button type="button" className={btnPrimary} onClick={() => { click(); setCreating(true); }}>
          <Plus className="w-3.5 h-3.5" /> New campaign
        </button>
      </div>

      {creating && (
        <form onSubmit={create} className={`${card} p-5 space-y-4`}>
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-bold">New campaign</h3>
            <button type="button" onClick={() => setCreating(false)} className="text-[#707684] hover:text-[#283A50]" aria-label="Close">
              <X className="w-4 h-4" />
            </button>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="space-y-1"><span className={label}>Campaign name</span>
              <input className={input} required value={name} onChange={(e) => setName(e.target.value)} placeholder="B.Tech admissions – November" />
            </label>
            <label className="space-y-1"><span className={label}>Template</span>
              <select className={input} required value={templateKey} onChange={(e) => setTemplateKey(e.target.value)}>
                <option value="">{approved.length ? "Choose an approved template" : "No approved templates yet"}</option>
                {approved.map((t) => <option key={t.id} value={`${t.name}|${t.language}`}>{t.name} ({t.language})</option>)}
              </select>
            </label>
          </div>
          {tmpl && (
            <div className="p-3 rounded-lg bg-[#FAF5E9]/60 border border-[#E9E1D4] text-xs space-y-2">
              <p className="text-[#707684] whitespace-pre-wrap">{templateBody(tmpl)}</p>
              {Array.from({ length: nVars }, (_, i) => String(i + 1)).map((k) => (
                <label key={k} className="flex items-center gap-2">
                  <span className="font-mono text-[11px] w-10">{`{{${k}}}`}</span>
                  <input className={input} required value={vars[k] || ""} onChange={(e) => setVars({ ...vars, [k]: e.target.value })}
                    placeholder={k === "1" ? "{name}" : "{course} or fixed text"} />
                </label>
              ))}
              {nVars > 0 && <p className="text-[10.5px] text-[#707684]">Use {"{name}"} or {"{course}"} to fill from each lead, or type fixed text.</p>}
            </div>
          )}
          <div className="space-y-2">
            <span className={label}>Who gets it</span>
            <div className="flex gap-1 text-[11px] font-medium">
              {([["leads", "Leads from calls"], ["conversations", "Everyone who chatted"], ["csv", "Paste a list"]] as const).map(([id, l]) => (
                <button key={id} type="button" onClick={() => setSource(id)}
                  className={`px-2.5 py-1 rounded cursor-pointer ${source === id ? "bg-[#283A50] text-white font-semibold" : "text-[#707684] bg-[#FAF5E9] hover:text-[#283A50]"}`}>
                  {l}
                </button>
              ))}
            </div>
            {source === "leads" && (
              <div className="flex flex-wrap gap-2">
                {LEAD_STATUSES.map((s) => (
                  <label key={s} className="flex items-center gap-1 text-[11px] cursor-pointer">
                    <input type="checkbox" className="accent-[#283A50]" checked={statuses.includes(s)}
                      onChange={(e) => setStatuses(e.target.checked ? [...statuses, s] : statuses.filter((x) => x !== s))} />
                    {s.replace(/_/g, " ")}
                  </label>
                ))}
                <span className="text-[10.5px] text-[#707684]">(none ticked = all leads)</span>
              </div>
            )}
            {source === "csv" && (
              <textarea className={`${input} font-mono`} rows={4} value={csv} onChange={(e) => setCsv(e.target.value)}
                placeholder={"phone,name,course\n9876543210,Ravi,B.Tech CSE"} />
            )}
            {preview && (
              <p className="text-[11px] text-[#707684]">
                <strong className="text-[#283A50]">{preview.sendable}</strong> will receive it
                {preview.opted_out > 0 && ` · ${preview.opted_out} opted out`}
                {preview.duplicates > 0 && ` · ${preview.duplicates} duplicates`}
                {preview.invalid > 0 && ` · ${preview.invalid} invalid numbers`}
                {preview.sendable > preview.cap && ` · capped at ${preview.cap}`}
              </p>
            )}
          </div>
          <label className="flex items-start gap-2 text-xs cursor-pointer">
            <input type="checkbox" className="mt-0.5 accent-[#283A50]" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
            <span>I confirm everyone on this list agreed to receive WhatsApp messages from us. Messaging people without consent can get the number blocked by Meta.</span>
          </label>
          <button type="submit" className={btnPrimary} disabled={saving || !tmpl || !consent}>
            {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />} Save draft
          </button>
        </form>
      )}

      <div className={`${card} overflow-hidden`}>
        {campaigns.length === 0 ? (
          <div className="p-10 text-center text-xs text-[#707684] space-y-1">
            <Megaphone className="w-8 h-8 text-[#E9E1D4] mx-auto" />
            <p className="font-semibold text-[#283A50]">No campaigns yet</p>
          </div>
        ) : (
          <div className="divide-y divide-[#E9E1D4]/60">
            {campaigns.map((c) => {
              const sendable = Math.max(0, c.total_recipients - c.skipped_count);
              const pct = sendable ? Math.round(((c.sent_count + c.failed_count) / sendable) * 100) : 0;
              return (
                <div key={c.id} className="p-4 flex flex-col md:flex-row md:items-center gap-3 justify-between">
                  <div className="min-w-0 space-y-1">
                    <div className="flex items-center gap-2">
                      <strong className="text-sm truncate">{c.name}</strong>
                      <Pill tone={statusTone(c.status)}>{c.status}</Pill>
                    </div>
                    <div className="text-[11px] text-[#707684] font-mono">{c.template_name} · {sendable} recipients{c.skipped_count ? ` · ${c.skipped_count} skipped` : ""}</div>
                    {c.status === "running" && (
                      <div className="w-56 h-1.5 bg-[#FAF5E9] rounded-full overflow-hidden border border-[#E9E1D4]">
                        <div className="h-full bg-[#3B6655]" style={{ width: `${pct}%` }} />
                      </div>
                    )}
                  </div>
                  <div className="flex items-center gap-4 text-xs">
                    {[["Sent", c.sent_count], ["Delivered", c.delivered_count], ["Read", c.read_count], ["Replied", c.replied_count], ["Failed", c.failed_count]].map(([k, v]) => (
                      <div key={k as string} className="text-center">
                        <div className="font-bold">{v as number}</div>
                        <div className="text-[10px] text-[#707684]">{k as string}</div>
                      </div>
                    ))}
                    <div className="flex gap-1.5">
                      {(c.status === "draft" || c.status === "paused") && (
                        <button type="button" className={btnPrimary}
                          onClick={() => window.confirm(`Send "${c.template_name}" to ${sendable} people now?`) && act(() => whatsappApi.startCampaign(orgId, c.id), "Campaign started")}>
                          <Play className="w-3.5 h-3.5" /> {c.status === "paused" ? "Resume" : "Start"}
                        </button>
                      )}
                      {c.status === "running" && (
                        <button type="button" className={btnSecondary} onClick={() => act(() => whatsappApi.pauseCampaign(orgId, c.id), "Campaign paused")}>
                          <Pause className="w-3.5 h-3.5" /> Pause
                        </button>
                      )}
                      {["draft", "paused", "running"].includes(c.status) && (
                        <button type="button" className={btnSecondary}
                          onClick={() => window.confirm("Cancel this campaign? Unsent messages won't be sent.") && act(() => whatsappApi.cancelCampaign(orgId, c.id), "Campaign cancelled")}>
                          Cancel
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

// ===========================================================================
// Settings (chatbot, post-call shares, opt-outs)
// ===========================================================================
function SettingsPanel({ orgId, integration, onChanged, showToast }: { orgId: string; integration: WaIntegration; onChanged: () => void; showToast: ToastFn }) {
  const s = integration.settings;
  const shares = s?.post_call_shares || {};
  const [chatbot, setChatbot] = useState(s?.chatbot_enabled ?? true);
  const [pauseOnApp, setPauseOnApp] = useState(s?.pause_bot_on_app_reply ?? true);
  const [autoFollowup, setAutoFollowup] = useState(s?.allow_inferred_followup ?? false);
  const [locTemplate, setLocTemplate] = useState(shares.location?.template_name || "");
  const [lat, setLat] = useState(String((shares.location?.header as Record<string, unknown> | undefined)?.latitude ?? ""));
  const [lng, setLng] = useState(String((shares.location?.header as Record<string, unknown> | undefined)?.longitude ?? ""));
  const [placeName, setPlaceName] = useState(String((shares.location?.header as Record<string, unknown> | undefined)?.name ?? ""));
  const [broTemplate, setBroTemplate] = useState(shares.brochure?.template_name || "");
  const [broUrl, setBroUrl] = useState(String((shares.brochure?.header as Record<string, unknown> | undefined)?.url ?? ""));
  const [optOuts, setOptOuts] = useState<Array<{ phone: string; reason: string; created_at: string }>>([]);
  const [newOptOut, setNewOptOut] = useState("");
  const [saving, setSaving] = useState(false);

  const [tick, setTick] = useState(0);
  const loadOptOuts = () => setTick((t) => t + 1);

  useEffect(() => {
    let alive = true;
    whatsappApi.optOuts(orgId).then((d) => { if (alive) setOptOuts(d); }).catch(() => {});
    return () => { alive = false; };
  }, [orgId, tick]);

  if (!integration.connected) return <NotConnected />;

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    const post_call_shares: Record<string, { template_name: string; language: string; header: Record<string, unknown> }> = {};
    if (locTemplate && lat && lng) {
      post_call_shares.location = { template_name: locTemplate, language: "en",
        header: { type: "location", latitude: Number(lat), longitude: Number(lng), name: placeName } };
    }
    if (broTemplate && broUrl) {
      post_call_shares.brochure = { template_name: broTemplate, language: "en",
        header: { type: "document", url: broUrl, filename: "Brochure.pdf" } };
    }
    try {
      await whatsappApi.updateSettings(orgId, { chatbot_enabled: chatbot, pause_bot_on_app_reply: pauseOnApp, allow_inferred_followup: autoFollowup, post_call_shares });
      showToast("WhatsApp settings saved.");
      onChanged();
    } catch (err) {
      showToast(errText(err), true);
    } finally {
      setSaving(false);
    }
  };

  const toggle = (checked: boolean, set: (v: boolean) => void, title: string, desc: string) => (
    <label className="flex items-start justify-between gap-4 py-3 cursor-pointer">
      <span>
        <span className="text-xs font-semibold block">{title}</span>
        <span className="text-[11px] text-[#707684]">{desc}</span>
      </span>
      <input type="checkbox" className="mt-1 accent-[#283A50] w-4 h-4 shrink-0" checked={checked} onChange={(e) => set(e.target.checked)} />
    </label>
  );

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
      <form onSubmit={save} className={`${card} p-5 lg:col-span-2 space-y-4`}>
        <div className="divide-y divide-[#E9E1D4]">
          {toggle(chatbot, setChatbot, "Your agent answers WhatsApp chats", "Uses the same knowledge base as your voice agent. Off = your team answers everything.")}
          {toggle(pauseOnApp, setPauseOnApp, "Pause Your agent when the team replies from the phone app", "Avoids Your agent and a person both answering the same customer.")}
          {toggle(autoFollowup, setAutoFollowup, "Send post-call info when the caller showed interest", "Off = only when the caller asked for it on the call.")}
        </div>
        <div className="space-y-3 pt-2 border-t border-[#E9E1D4]">
          <h3 className="text-sm font-bold pt-3">After-call sharing</h3>
          <p className="text-[11px] text-[#707684]">When a caller asks for the location or brochure, Your agent sends it on WhatsApp using these approved templates.</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="space-y-1"><span className={label}>Location template</span>
              <input className={input} value={locTemplate} onChange={(e) => setLocTemplate(e.target.value)} placeholder="campus_location" /></label>
            <label className="space-y-1"><span className={label}>Place name</span>
              <input className={input} value={placeName} onChange={(e) => setPlaceName(e.target.value)} placeholder="Main campus" /></label>
            <label className="space-y-1"><span className={label}>Latitude</span>
              <input className={input} inputMode="decimal" value={lat} onChange={(e) => setLat(e.target.value)} placeholder="17.4401" /></label>
            <label className="space-y-1"><span className={label}>Longitude</span>
              <input className={input} inputMode="decimal" value={lng} onChange={(e) => setLng(e.target.value)} placeholder="78.3489" /></label>
            <label className="space-y-1"><span className={label}>Brochure template</span>
              <input className={input} value={broTemplate} onChange={(e) => setBroTemplate(e.target.value)} placeholder="brochure_share" /></label>
            <label className="space-y-1"><span className={label}>Brochure PDF link</span>
              <input className={input} type="url" value={broUrl} onChange={(e) => setBroUrl(e.target.value)} placeholder="https://…/brochure.pdf" /></label>
          </div>
        </div>
        <button type="submit" className={btnPrimary} disabled={saving}>
          {saving && <Loader2 className="w-3.5 h-3.5 animate-spin" />} Save settings
        </button>
      </form>

      <div className={`${card} p-5 space-y-3`}>
        <h3 className="text-sm font-bold">Opted out ({optOuts.length})</h3>
        <p className="text-[11px] text-[#707684]">These numbers replied STOP or were added by your team. Campaigns skip them.</p>
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (!newOptOut.trim()) return;
            try {
              await whatsappApi.addOptOut(orgId, newOptOut.trim());
              setNewOptOut("");
              loadOptOuts();
            } catch (err) {
              showToast(errText(err), true);
            }
          }}
          className="flex gap-2"
        >
          <input className={input} value={newOptOut} onChange={(e) => setNewOptOut(e.target.value)} placeholder="+91 98765 43210" />
          <button type="submit" className={btnSecondary}>Add</button>
        </form>
        <ul className="divide-y divide-[#E9E1D4]/60 max-h-72 overflow-y-auto text-xs">
          {optOuts.map((o) => (
            <li key={o.phone} className="py-2 flex items-center justify-between gap-2">
              <span className="font-mono">{o.phone}</span>
              <span className="text-[10px] text-[#707684]">{o.reason === "staff" ? "Added by team" : "Replied STOP"}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
