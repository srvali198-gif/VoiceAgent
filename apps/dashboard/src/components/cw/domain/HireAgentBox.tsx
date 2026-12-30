"use client";

import * as React from "react";
import {
  ArrowRight,
  Building2,
  Car,
  GraduationCap,
  Headphones,
  Landmark,
  LayoutGrid,
  Lock,
  Megaphone,
  Mic,
  PhoneIncoming,
  School,
  Sofa,
  Square,
  Stethoscope,
  UtensilsCrossed,
  Zap,
  Loader2,
  Sparkles,
  type LucideIcon,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { AGENT_TEMPLATES, type AgentTemplate, type TemplateIcon } from "@/lib/ui/agentTemplates";
import { agentsApi } from "@/lib/api/agentsApi";
import { useOrgId } from "@/lib/query/hooks";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { Check, ChevronDown } from "lucide-react";

export type CallLanguage = "en-IN" | "hi-IN" | "te-IN";
export interface HirePrefill {
  purpose?: string;
  language?: CallLanguage;
  templateId?: string;
  naturalSpoken?: boolean;
}

const LANGUAGES: { value: CallLanguage; label: string }[] = [
  { value: "te-IN", label: "తెలుగు (Telugu)" },
  { value: "en-IN", label: "English" },
  { value: "hi-IN", label: "हिन्दी (Hindi)" },
];

const PLACEHOLDER: Record<CallLanguage, string> = {
  "en-IN": "Answer every call to our number. Greet the caller, find out what they need, take their name and number, and tell them our team will call back within one working day.",
  "te-IN": "మా నంబర్‌కు వచ్చే ప్రతి కాల్‌కు జవాబు ఇవ్వండి. కాలర్‌ను పలకరించి, వారికి ఏం కావాలో తెలుసుకుని, పేరు, నంబర్ తీసుకుని, మా టీమ్ ఒక పని దినంలో తిరిగి కాల్ చేస్తుందని చెప్పండి.",
  "hi-IN": "हमारे नंबर पर आने वाली हर कॉल का जवाब दें। कॉलर का स्वागत करें, उनकी ज़रूरत समझें, नाम और नंबर लें, और बताएं कि हमारी टीम एक कार्य दिवस में वापस कॉल करेगी।",
};

/** Fallback artwork when a template has no photo: an icon on a tinted panel (ours, no stock images). */
const TEMPLATE_ART: Record<TemplateIcon, { icon: LucideIcon; from: string; to: string; ink: string }> = {
  college: { icon: GraduationCap, from: "#eef0ff", to: "#d6dcff", ink: "#3a46c8" },
  hospital: { icon: Stethoscope, from: "#e6f7f1", to: "#c4ecdd", ink: "#0f7a5c" },
  coaching: { icon: School, from: "#fff4de", to: "#ffe0aa", ink: "#a15c00" },
  realestate: { icon: Building2, from: "#f3eeff", to: "#e0d2ff", ink: "#5b3fd6" },
  dealership: { icon: Car, from: "#ffecea", to: "#ffcfc8", ink: "#b3321f" },
  restaurant: { icon: UtensilsCrossed, from: "#fff1e8", to: "#ffd6bb", ink: "#b2520f" },
  support: { icon: Headphones, from: "#e8f6ff", to: "#c6e8fb", ink: "#0b6c9e" },
  bfsi: { icon: Landmark, from: "#eef2f6", to: "#d5dde7", ink: "#334155" },
  interiors: { icon: Sofa, from: "#f6f0e8", to: "#e8dac6", ink: "#7a5a2e" },
  scratch: { icon: LayoutGrid, from: "#f1f2f4", to: "#dfe2e7", ink: "#4a5160" },
};

/** Gallery order: closest to the reference first, then our extra industries. */
const GALLERY_ORDER = ["bfsi", "realestate", "coaching", "hospital", "dealership", "interiors", "college", "restaurant", "support"];

export function TemplateCard({ t, onPick, selected }: { t: AgentTemplate; onPick: (t: AgentTemplate) => void; selected?: boolean }) {
  const art = TEMPLATE_ART[t.icon];
  const Icon = art.icon;
  return (
    <button
      type="button"
      onClick={() => onPick(t)}
      aria-pressed={selected}
      className={cn(
        "group overflow-hidden rounded-cw-lg border bg-cw-surface text-left transition hover:shadow-cw-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]",
        selected ? "border-cw-brand ring-1 ring-cw-brand" : "border-cw-border"
      )}
    >
      <div className={cn("relative h-32 overflow-hidden", !t.image && "cw-tpl-art")} style={t.image ? undefined : { background: `linear-gradient(135deg, ${art.from}, ${art.to})` }}>
        {t.image ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={t.image} alt="" className="h-full w-full object-cover transition-transform duration-300 group-hover:scale-[1.03]" />
        ) : (
          <Icon className="absolute -bottom-4 -right-2 h-28 w-28 opacity-25 transition-transform duration-300 group-hover:scale-105" style={{ color: art.ink }} aria-hidden />
        )}
        <div className="absolute inset-x-0 bottom-0 h-10 bg-gradient-to-t from-[var(--cw-surface)] to-transparent" />
        <span className="absolute left-3 top-3 flex h-7 w-7 items-center justify-center rounded-cw-sm bg-white/95 shadow-cw">
          <Icon className="h-3.5 w-3.5" style={{ color: art.ink }} aria-hidden />
        </span>
      </div>
      <div className="px-4 pb-4 pt-1">
        <p className="text-sm font-semibold text-cw-text">{t.title}</p>
        <p className="mt-1 text-xs leading-relaxed text-cw-muted">{t.description}</p>
      </div>
    </button>
  );
}

/** Mic: records in the browser and fills the box via the backend's Sarvam transcription (agents/transcribe-instruction). */
function useDictation(onText: (t: string) => void) {
  const orgId = useOrgId();
  const [state, setState] = React.useState<"idle" | "recording" | "working">("idle");
  const [error, setError] = React.useState<string | null>(null);
  const rec = React.useRef<MediaRecorder | null>(null);

  const start = async () => {
    setError(null);
    if (!orgId || typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      setError("Voice typing isn't available in this browser.");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const chunks: Blob[] = [];
      const r = new MediaRecorder(stream);
      r.ondataavailable = (e) => e.data.size && chunks.push(e.data);
      r.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        setState("working");
        try {
          const res = await agentsApi.transcribeInstruction(orgId, new Blob(chunks, { type: r.mimeType || "audio/webm" }), "instruction.webm");
          if (res?.transcription) onText(res.transcription);
          else setError("No speech heard. Try again, or type it.");
        } catch {
          setError("Couldn't turn that into text. You can type it instead.");
        } finally {
          setState("idle");
        }
      };
      rec.current = r;
      r.start();
      setState("recording");
    } catch {
      setError("Microphone permission was not given.");
    }
  };
  const stop = () => rec.current?.state === "recording" && rec.current.stop();
  return { state, error, start, stop };
}

function LanguagePicker({ value, onChange }: { value: CallLanguage; onChange: (v: CallLanguage) => void }) {
  const current = LANGUAGES.find((l) => l.value === value)!;
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button
          aria-label={`Call language: ${current.label}`}
          className="inline-flex items-center gap-1 rounded-cw-sm px-1.5 py-0.5 font-semibold text-[#c9b8ff] hover:bg-white/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white/50"
        >
          {current.label}
          <ChevronDown className="h-4 w-4" aria-hidden />
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content sideOffset={6} className="cw-root z-50 min-w-[180px] rounded-cw border border-cw-border bg-cw-surface p-1 text-cw-text shadow-cw-lg">
          {LANGUAGES.map((l) => (
            <DropdownMenu.Item
              key={l.value}
              onSelect={() => onChange(l.value)}
              className="flex cursor-pointer items-center gap-2 rounded-cw-sm px-2 py-1.5 text-sm outline-none data-[highlighted]:bg-cw-surface-2"
            >
              <span className="w-4">{l.value === value && <Check className="h-3.5 w-3.5" aria-hidden />}</span>
              {l.label}
            </DropdownMenu.Item>
          ))}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

type Mode = "inbound" | "instant" | "bulk";
const MODES: { id: Mode; icon: LucideIcon; title: string; helper: string; lockLabel?: string }[] = [
  { id: "instant", icon: Zap, title: "Instant", helper: "Calls new leads in seconds", lockLabel: "Coming soon" },
  { id: "bulk", icon: Megaphone, title: "Bulk", helper: "Works through a list", lockLabel: "Locked" },
  { id: "inbound", icon: PhoneIncoming, title: "Inbound", helper: "Answers your incoming calls" },
];

/**
 * "What should your next AI employee do?" Continue hands the typed job, call language, template
 * and the natural-speech choice to the Create Agent wizard. Only Inbound can be picked: outbound
 * stays blocked, so Instant and Bulk can never place a call from here.
 */
export function HireAgentBox({ onContinue }: { onContinue: (p: HirePrefill) => void; outboundBlocked?: boolean }) {
  const [text, setText] = React.useState("");
  const [language, setLanguage] = React.useState<CallLanguage>("te-IN");
  const [natural, setNatural] = React.useState(true);
  const [templateId, setTemplateId] = React.useState<string | undefined>();
  const tpl = AGENT_TEMPLATES.find((t) => t.id === templateId);
  const dictation = useDictation((t) => setText((prev) => (prev ? `${prev} ${t}` : t)));

  const pick = (t: AgentTemplate) => {
    setTemplateId(t.id);
    if (!text.trim() || AGENT_TEMPLATES.some((x) => x.instructions === text)) setText(t.instructions);
    document.getElementById("hire-box-text")?.focus();
  };

  const gallery = GALLERY_ORDER.map((id) => AGENT_TEMPLATES.find((t) => t.id === id)).filter(Boolean) as AgentTemplate[];

  return (
    <div className="mx-auto max-w-[880px] space-y-10">
      <section
        aria-labelledby="hire-box-title"
        className="rounded-[16px] p-1.5 shadow-[0_20px_60px_-20px_rgba(74,47,168,0.55)]"
        style={{ background: "linear-gradient(140deg, var(--cw-hero-from), var(--cw-hero-via) 55%, var(--cw-hero-to))" }}
      >
        <div className="px-4 pb-3 pt-4 text-white">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <h2 id="hire-box-title" className="text-lg font-semibold">
              What should your next AI employee do?
            </h2>
            <span className="text-lg text-white/60">in</span>
            <LanguagePicker value={language} onChange={setLanguage} />
            <label className="ml-auto flex cursor-pointer items-center gap-2 text-xs text-white/85">
              <input type="checkbox" checked={natural} onChange={(e) => setNatural(e.target.checked)} className="h-4 w-4 accent-[#9a85ff]" />
              Natural spoken
            </label>
          </div>
        </div>

        <div className="rounded-[12px] border border-white/10 bg-white/[0.06] p-3 backdrop-blur-sm focus-within:border-white/30">
          <label htmlFor="hire-box-text" className="sr-only">
            What the agent should do on calls
          </label>
          <textarea
            id="hire-box-text"
            rows={4}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={PLACEHOLDER[language]}
            lang={language.slice(0, 2)}
            className="w-full resize-none bg-transparent text-[15px] leading-relaxed text-white placeholder:text-white/45 focus:outline-none"
          />
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <a
              href="#templates"
              className="inline-flex items-center gap-1.5 rounded-full border border-white/20 px-3 py-1 text-xs text-white/90 hover:bg-white/10"
            >
              <LayoutGrid className="h-3.5 w-3.5" aria-hidden /> {tpl ? tpl.title : "Templates"}
            </a>
            {dictation.error && <span className="text-xs text-[#ffb4b4]">{dictation.error}</span>}
            <div className="ml-auto flex items-center gap-2">
              <button
                type="button"
                onClick={dictation.state === "recording" ? dictation.stop : dictation.start}
                disabled={dictation.state === "working"}
                aria-label={dictation.state === "recording" ? "Stop and use what I said" : "Speak instead of typing"}
                className={cn(
                  "flex h-9 w-9 items-center justify-center rounded-full border border-white/20 text-white hover:bg-white/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white/50",
                  dictation.state === "recording" && "border-[#ff8a8a] bg-[#ff5c5c]/20"
                )}
              >
                {dictation.state === "working" ? (
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                ) : dictation.state === "recording" ? (
                  <Square className="h-3.5 w-3.5" aria-hidden />
                ) : (
                  <Mic className="h-4 w-4" aria-hidden />
                )}
              </button>
              <button
                type="button"
                onClick={() => onContinue({ purpose: text.trim() || undefined, language, templateId, naturalSpoken: natural })}
                className="inline-flex h-9 items-center gap-1.5 rounded-full bg-white px-4 text-sm font-medium text-[#2e1d6b] hover:bg-white/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white/50"
              >
                Continue <ArrowRight className="h-4 w-4" aria-hidden />
              </button>
            </div>
          </div>
        </div>

        <div className="mt-1.5 grid gap-1.5 sm:grid-cols-3" role="radiogroup" aria-label="Call type">
          {MODES.map((m) => {
            const Icon = m.icon;
            const active = m.id === "inbound";
            return (
              <div
                key={m.id}
                role="radio"
                aria-checked={active}
                aria-disabled={!active}
                title={!active ? "Outbound calling is blocked until DLT registration, a paid Exotel plan and legal sign-off are done." : undefined}
                className={cn(
                  "flex items-center gap-3 rounded-[12px] border px-3 py-2.5 text-white",
                  active ? "border-white/50 bg-white/[0.14]" : "border-white/10 bg-white/[0.04]"
                )}
              >
                <span className={cn("flex h-7 w-7 shrink-0 items-center justify-center rounded-cw-sm", active ? "bg-white text-[#2e1d6b]" : "bg-white/10 text-white/80")}>
                  <Icon className="h-3.5 w-3.5" aria-hidden />
                </span>
                <div className="min-w-0 flex-1">
                  <p className={cn("text-sm font-medium", !active && "text-white/80")}>{m.title}</p>
                  <p className="truncate text-xs text-white/60">{m.helper}</p>
                </div>
                {m.lockLabel && (
                  <span className="flex shrink-0 items-center gap-1 rounded-full bg-white/10 px-2 py-0.5 text-[10px] text-white/75">
                    <Lock className="h-2.5 w-2.5" aria-hidden /> {m.lockLabel}
                  </span>
                )}
              </div>
            );
          })}
        </div>
      </section>

      <section id="templates" aria-labelledby="templates-title" className="scroll-mt-24">
        <div className="mb-4 flex items-end gap-2">
          <h2 id="templates-title" className="text-lg font-semibold text-cw-text">
            Templates
          </h2>
          <span className="pb-0.5 text-xs text-cw-muted">Pick your kind of business. It fills in the job and a matching voice.</span>
          <Sparkles className="ml-auto h-4 w-4 text-cw-subtle" aria-hidden />
        </div>
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {gallery.map((t) => (
            <TemplateCard key={t.id} t={t} onPick={pick} selected={t.id === templateId} />
          ))}
        </div>
      </section>
    </div>
  );
}
