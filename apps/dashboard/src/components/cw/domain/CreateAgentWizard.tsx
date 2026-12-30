"use client";

import * as React from "react";
import { useQueryClient } from "@tanstack/react-query";
import { BookOpen, Check, FileText, Loader2, Mic2, Pause, Play, Plus, Rocket, Trash2, Upload, Users, X } from "lucide-react";
import { cn } from "@/lib/utils";
import { agentsApi } from "@/lib/api/agentsApi";
import { knowledgeApi } from "@/lib/api/knowledgeApi";
import { ApiError } from "@/lib/api/client";
import { AGENT_TEMPLATES } from "@/lib/ui/agentTemplates";
import { qk, useOrg, useVoiceCatalog, type CatalogVoice } from "@/lib/query/hooks";
import { Badge, Button, Dialog, EmptyState, ErrorState, Field, Input, Skeleton, Slider, toast } from "@/components/cw/ui";
import type { HirePrefill, CallLanguage } from "./HireAgentBox";

/** Same limits as the old wizard (PR 32): what fits in the agent's prompt. */
const FILE_LIMIT = 20_000;
const TOTAL_LIMIT = 30_000;

const LANGS: { value: CallLanguage; label: string }[] = [
  { value: "te-IN", label: "Telugu" },
  { value: "en-IN", label: "English" },
  { value: "hi-IN", label: "Hindi" },
];

/** Same ranges as the backend clamp (voice_catalog.clamp_voice_adjustment) and the voice engine. */
const ADJUST = [
  { key: "pace", label: "Speed", helper: "How fast the agent talks. 1.0x is normal.", min: 0.5, max: 2, step: 0.05, show: (v: number) => `${v.toFixed(2)}x` },
  { key: "pitch", label: "Pitch", helper: "A gentle lower or higher voice. 0 is natural.", min: -0.5, max: 0.5, step: 0.05, show: (v: number) => (v > 0 ? `+${v.toFixed(2)}` : v.toFixed(2)) },
  { key: "loudness", label: "Loudness", helper: "Softer or louder on the phone. 1.0x is normal.", min: 0.3, max: 2, step: 0.05, show: (v: number) => `${v.toFixed(2)}x` },
] as const;
type Adjust = { pace: number; pitch: number; loudness: number };

interface KnowledgeFile {
  title: string;
  filename: string;
  text: string;
  chars: number;
  truncated: boolean;
}

const STEPS = ["Job", "Knowledge", "Voice", "Review"] as const;

/**
 * Create Agent wizard (new look). Builds the same prompt and payload as the old wizard, so the
 * voice engine treats new agents exactly as before. The voice list is the backend's live catalog,
 * and Play uses the real Sarvam preview at the current slider values.
 */
export function CreateAgentWizard({
  open,
  onClose,
  prefill,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  prefill?: HirePrefill | null;
  onCreated?: (agentId: string) => void;
}) {
  const qc = useQueryClient();
  const { orgId, orgName } = useOrg();
  const tpl = AGENT_TEMPLATES.find((t) => t.id === prefill?.templateId);

  const [step, setStep] = React.useState(0);
  // Step 1: job
  const [name, setName] = React.useState("");
  const [job, setJob] = React.useState((prefill?.purpose || tpl?.instructions || "").trim());
  const [language, setLanguage] = React.useState<CallLanguage>(prefill?.language ?? "te-IN");
  const [natural, setNatural] = React.useState(prefill?.naturalSpoken ?? true);
  // Step 2: knowledge
  const [business, setBusiness] = React.useState(orgName ?? "");
  const [hours, setHours] = React.useState("");
  const [location, setLocation] = React.useState("");
  const [facts, setFacts] = React.useState<string[]>([]);
  const [factInput, setFactInput] = React.useState("");
  const [files, setFiles] = React.useState<KnowledgeFile[]>([]);
  const [uploading, setUploading] = React.useState(false);
  // Step 3: voice
  const voices = useVoiceCatalog();
  const [voiceId, setVoiceId] = React.useState<string | null>(tpl?.voiceId ?? null);
  const [gender, setGender] = React.useState<"all" | "Female" | "Male">("all");
  const [spokenName, setSpokenName] = React.useState<string | null>(null);
  const [adjust, setAdjust] = React.useState<Adjust>({ pace: 1, pitch: 0, loudness: 1 });
  const [playing, setPlaying] = React.useState<string | null>(null);
  const audioRef = React.useRef<HTMLAudioElement | null>(null);
  // Step 4
  const [saving, setSaving] = React.useState<"draft" | "live" | null>(null);

  const voice = voices.data?.find((v) => v.id === voiceId) ?? null;
  const sayName = (spokenName ?? voice?.name ?? "").trim();
  const usedChars = files.reduce((n, f) => n + f.chars, 0);

  const shown = (voices.data ?? [])
    .filter((v) => gender === "all" || v.gender === gender)
    // Voices made for the call language first.
    .sort((a, b) => Number(b.language === language) - Number(a.language === language));

  const stopAudio = () => {
    audioRef.current?.pause();
    audioRef.current = null;
    setPlaying(null);
  };
  React.useEffect(() => stopAudio, []);

  const play = async (v: CatalogVoice) => {
    if (!orgId) return;
    if (playing === v.id) return stopAudio();
    stopAudio();
    setPlaying(v.id);
    try {
      const res = await agentsApi.previewVoice(orgId, {
        text:
          language === "te-IN"
            ? `నమస్కారం! నేను ${v.name}. ${business || "మా"} కి కాల్ చేసినందుకు ధన్యవాదాలు. నేను మీకు ఎలా సహాయం చేయగలను?`
            : language === "hi-IN"
              ? `नमस्ते! मैं ${v.name} हूँ। ${business || "हमें"} कॉल करने के लिए धन्यवाद। मैं आपकी कैसे मदद कर सकती हूँ?`
              : `Hello! I am ${v.name}. Thank you for calling ${business || "us"}. How can I help you today?`,
        voice_id: v.id,
        language_code: language,
        speed: adjust.pace,
        pitch: adjust.pitch,
        loudness: adjust.loudness,
      });
      if (!res?.audio_base64) throw new Error("No audio");
      const a = new Audio(`data:audio/wav;base64,${res.audio_base64}`);
      audioRef.current = a;
      a.onended = () => setPlaying(null);
      await a.play();
    } catch (e) {
      setPlaying(null);
      toast.error(e instanceof ApiError ? e.message : "Couldn't play that voice. Try again.");
    }
  };

  const addFiles = async (list: FileList | null) => {
    if (!list || !orgId) return;
    setUploading(true);
    try {
      for (const f of Array.from(list)) {
        const res = await knowledgeApi.extractText(orgId, f);
        const text = res.text.slice(0, FILE_LIMIT);
        setFiles((prev) => [...prev, { ...res, text, chars: text.length, truncated: res.truncated || res.text.length > FILE_LIMIT }]);
      }
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : "Couldn't read that file. Try a PDF, Word, Excel, CSV or text file.");
    } finally {
      setUploading(false);
    }
  };

  const canNext = [name.trim().length > 0 && job.trim().length > 0, true, !!voice, true][step];

  const create = async (mode: "draft" | "live") => {
    if (!orgId || !voice) return;
    setSaving(mode);
    // Same prompt shape as the old wizard; {agent_name} is filled by the voice engine with the spoken name.
    const prompt = `You are {agent_name}, the phone assistant for ${business || orgName || "our organization"}.
Answer only from the knowledge below. If something is not covered, say the team will confirm and offer to connect the caller.

WHAT YOU DO ON CALLS:
${job.trim()}${natural ? "\n\nHOW YOU SPEAK: Talk like a friendly person on the phone: short sentences, simple everyday words, no lists or headings." : ""}

KNOWLEDGE:
- Organization: ${business || orgName}${hours ? `\n- Office Hours: ${hours}` : ""}${location ? `\n- Location: ${location}` : ""}
${facts.map((f) => `- ${f}`).join("\n")}${files
      .map((d) => `\n\nFROM "${d.title}":\n${d.text}`)
      .join("")
      .slice(0, TOTAL_LIMIT)}`;
    const status = mode === "live" ? "published" : "draft";
    try {
      const res = await agentsApi.createAgent(orgId, {
        name: name.trim(),
        agent_type: "admission_ai",
        description: job.trim(),
        is_active: mode === "live",
        status,
        config: {
          system_prompt: prompt,
          primary_language: language,
          voice_id: voice.id,
          voice_speed: adjust.pace,
          custom_settings: {
            status,
            institution_name: business || orgName,
            industry_template: tpl?.id ?? "custom",
            allowed_switch_languages: ["en-IN", "hi-IN", "te-IN"],
            response_language_policy: "locked_with_explicit_switch",
            agent_voice: {
              provider: "sarvam",
              speaker: voice.id,
              pace: adjust.pace,
              pitch: adjust.pitch,
              loudness: adjust.loudness,
              persona_name: sayName || voice.name,
              persona_gender: voice.gender.toLowerCase(),
            },
            knowledge_sources: files.map((d) => ({ title: d.title, filename: d.filename, chars: d.chars })),
          },
        },
      } as Parameters<typeof agentsApi.createAgent>[1]);
      await qc.invalidateQueries({ queryKey: qk.agents(orgId) });
      window.dispatchEvent(new CustomEvent("swaram-agent-saved", { detail: { agent: res, status } }));
      toast.success(
        mode === "live"
          ? `${name.trim()} is live. Link a phone number to it so callers can reach it.`
          : `${name.trim()} is saved as a draft. Apply it to live calls when you're ready.`
      );
      onCreated?.(res.id);
      onClose();
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : "Couldn't create the agent. Nothing was saved.");
    } finally {
      setSaving(null);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => {
        if (!o) {
          stopAudio();
          onClose();
        }
      }}
      wide
      title="Hire an agent"
      helper={`Step ${step + 1} of ${STEPS.length}: ${["What it does", "What it knows", "How it sounds", "Check and create"][step]}`}
      footer={
        <>
          {step > 0 && (
            <Button variant="ghost" onClick={() => setStep(step - 1)} className="mr-auto">
              Back
            </Button>
          )}
          {step < STEPS.length - 1 ? (
            <Button onClick={() => setStep(step + 1)} disabled={!canNext}>
              Continue
            </Button>
          ) : (
            <>
              <Button variant="secondary" loading={saving === "draft"} disabled={!!saving} onClick={() => create("draft")}>
                Save as draft
              </Button>
              <Button loading={saving === "live"} disabled={!!saving} onClick={() => create("live")}>
                <Rocket aria-hidden /> Create and apply to live calls
              </Button>
            </>
          )}
        </>
      }
    >
      <ol className="mb-5 flex gap-1.5" aria-label="Steps">
        {STEPS.map((s, i) => (
          <li key={s} className="flex-1">
            <div className={cn("h-1 rounded-full", i <= step ? "bg-cw-brand" : "bg-cw-surface-2")} />
            <p className={cn("mt-1 text-[11px]", i === step ? "font-medium text-cw-text" : "text-cw-subtle")}>{s}</p>
          </li>
        ))}
      </ol>

      {step === 0 && (
        <div className="space-y-4">
          {tpl && <Badge tone="brand">Template: {tpl.title}</Badge>}
          <Field label="Agent name" helper="Shown in your dashboard, for example Ria - TechPark." htmlFor="w-name">
            <Input id="w-name" value={name} onChange={(e) => setName(e.target.value)} placeholder={tpl?.namePlaceholder ?? "e.g. Ria - TechPark"} />
          </Field>
          <Field label="What it does on calls" helper="In your own words. The agent follows this on every call." htmlFor="w-job">
            <textarea
              id="w-job"
              rows={5}
              value={job}
              onChange={(e) => setJob(e.target.value)}
              className="w-full rounded-cw border border-cw-border bg-cw-surface px-3 py-2 text-sm text-cw-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]"
            />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Call language" helper="The agent starts in this language and follows the caller if they switch.">
              <div className="flex gap-1.5">
                {LANGS.map((l) => (
                  <button
                    key={l.value}
                    onClick={() => setLanguage(l.value)}
                    aria-pressed={language === l.value}
                    className={cn(
                      "flex-1 rounded-cw border px-2 py-1.5 text-sm",
                      language === l.value ? "border-cw-brand bg-cw-brand-soft text-cw-brand" : "border-cw-border text-cw-muted hover:bg-cw-surface-2"
                    )}
                  >
                    {l.label}
                  </button>
                ))}
              </div>
            </Field>
            <Field label="Natural spoken" helper="Short sentences and everyday words, like a person on the phone.">
              <label className="flex h-9 cursor-pointer items-center gap-2 text-sm">
                <input type="checkbox" checked={natural} onChange={(e) => setNatural(e.target.checked)} className="h-4 w-4 accent-[var(--cw-brand)]" />
                Speak naturally
              </label>
            </Field>
          </div>
        </div>
      )}

      {step === 1 && (
        <div className="space-y-4">
          <p className="text-xs text-cw-muted">The agent only answers from what you put here. Anything missing, it says the team will confirm.</p>
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="Business name" htmlFor="w-biz">
              <Input id="w-biz" value={business} onChange={(e) => setBusiness(e.target.value)} />
            </Field>
            <Field label="Office hours" htmlFor="w-hours">
              <Input id="w-hours" value={hours} onChange={(e) => setHours(e.target.value)} placeholder="Mon–Sat, 9 am–7 pm" />
            </Field>
            <Field label="Address" htmlFor="w-loc">
              <Input id="w-loc" value={location} onChange={(e) => setLocation(e.target.value)} placeholder="Ameerpet, Hyderabad" />
            </Field>
          </div>

          <Field label="Facts" helper={tpl ? `Ideas: ${tpl.factIdeas.join(", ")}.` : "Fees, timings, courses or services, one per line."}>
            <div className="flex gap-2">
              <Input
                value={factInput}
                onChange={(e) => setFactInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && factInput.trim()) {
                    e.preventDefault();
                    setFacts([...facts, factInput.trim()]);
                    setFactInput("");
                  }
                }}
                placeholder="e.g. Python course fee is ₹25,000 including GST"
                aria-label="New fact"
              />
              <Button
                variant="secondary"
                disabled={!factInput.trim()}
                onClick={() => {
                  setFacts([...facts, factInput.trim()]);
                  setFactInput("");
                }}
              >
                <Plus aria-hidden /> Add
              </Button>
            </div>
          </Field>
          {facts.length > 0 && (
            <ul className="space-y-1">
              {facts.map((f, i) => (
                <li key={i} className="flex items-center gap-2 rounded-cw-sm bg-cw-surface-2 px-3 py-1.5 text-sm">
                  <Check className="h-3.5 w-3.5 text-cw-success" aria-hidden />
                  <span className="flex-1">{f}</span>
                  <button aria-label={`Remove ${f}`} onClick={() => setFacts(facts.filter((_, j) => j !== i))} className="text-cw-subtle hover:text-cw-danger">
                    <X className="h-3.5 w-3.5" />
                  </button>
                </li>
              ))}
            </ul>
          )}

          <div className="rounded-cw border border-dashed border-cw-border-strong p-4">
            <div className="flex items-center gap-3">
              <Upload className="h-4 w-4 text-cw-muted" aria-hidden />
              <div className="flex-1">
                <p className="text-sm font-medium">Upload a file</p>
                <p className="text-xs text-cw-muted">PDF, Word, Excel, CSV or text. Up to 20,000 characters a file, 30,000 in all ({usedChars.toLocaleString("en-IN")} used).</p>
              </div>
              <Button asChild variant="secondary" size="sm" loading={uploading}>
                <label className="cursor-pointer">
                  {uploading ? <Loader2 className="animate-spin" aria-hidden /> : <BookOpen aria-hidden />} Choose file
                  <input
                    type="file"
                    multiple
                    accept=".pdf,.doc,.docx,.xls,.xlsx,.csv,.txt,.md"
                    className="sr-only"
                    onChange={(e) => {
                      addFiles(e.target.files);
                      e.target.value = "";
                    }}
                  />
                </label>
              </Button>
            </div>
            {files.length > 0 && (
              <ul className="mt-3 space-y-1">
                {files.map((f, i) => (
                  <li key={i} className="flex items-center gap-2 text-sm">
                    <FileText className="h-3.5 w-3.5 text-cw-subtle" aria-hidden />
                    <span className="flex-1 truncate">{f.title}</span>
                    <span className="text-xs text-cw-subtle">{f.chars.toLocaleString("en-IN")} chars{f.truncated ? " (cut)" : ""}</span>
                    <button aria-label={`Remove ${f.title}`} onClick={() => setFiles(files.filter((_, j) => j !== i))} className="text-cw-subtle hover:text-cw-danger">
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}

      {step === 2 && (
        <div className="space-y-4">
          <div className="flex items-center gap-2">
            <p className="flex-1 text-xs text-cw-muted">Press play to hear each voice say a greeting in {LANGS.find((l) => l.value === language)?.label}, at the settings below.</p>
            {(["all", "Female", "Male"] as const).map((g) => (
              <button
                key={g}
                onClick={() => setGender(g)}
                aria-pressed={gender === g}
                className={cn("rounded-full px-2.5 py-1 text-xs", gender === g ? "bg-cw-brand-soft text-cw-brand" : "text-cw-muted hover:bg-cw-surface-2")}
              >
                {g === "all" ? "All" : g}
              </button>
            ))}
          </div>
          {voices.isLoading ? (
            <div className="grid gap-2 sm:grid-cols-2">
              {[0, 1, 2, 3].map((i) => (
                <Skeleton key={i} className="h-16 w-full" />
              ))}
            </div>
          ) : voices.isError ? (
            <ErrorState title="Couldn't load voices" error={voices.error} onRetry={() => voices.refetch()} />
          ) : shown.length === 0 ? (
            <EmptyState icon={Mic2} title="No voices match" helper="Try All to see every voice." />
          ) : (
            <div role="radiogroup" aria-label="Voice" className="grid max-h-64 gap-2 overflow-y-auto pr-1 sm:grid-cols-2">
              {shown.map((v) => (
                <div
                  key={v.id}
                  role="radio"
                  aria-checked={voiceId === v.id}
                  tabIndex={0}
                  onClick={() => setVoiceId(v.id)}
                  onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), setVoiceId(v.id))}
                  className={cn(
                    "flex cursor-pointer items-center gap-3 rounded-cw border p-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]",
                    voiceId === v.id ? "border-cw-brand bg-cw-brand-soft" : "border-cw-border hover:bg-cw-surface-2"
                  )}
                >
                  <button
                    type="button"
                    aria-label={playing === v.id ? `Stop ${v.name}` : `Play ${v.name}`}
                    onClick={(e) => {
                      e.stopPropagation();
                      play(v);
                    }}
                    className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-cw-surface text-cw-brand shadow-cw"
                  >
                    {playing === v.id ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                  </button>
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium">
                      {v.name} <span className="text-xs font-normal text-cw-subtle">· {v.gender}</span>
                    </p>
                    <p className="truncate text-xs text-cw-muted">
                      {LANGS.find((l) => l.value === v.language)?.label ?? v.language} · {v.tone}
                    </p>
                  </div>
                  {v.language === language && <Badge tone="success">Fits</Badge>}
                </div>
              ))}
            </div>
          )}

          <div className="grid gap-4 rounded-cw bg-cw-surface-2 p-3 sm:grid-cols-3">
            {ADJUST.map((s) => (
              <div key={s.key}>
                <div className="mb-1 flex justify-between text-xs">
                  <span className="font-medium text-cw-text">{s.label}</span>
                  <span className="tabular-nums text-cw-muted">{s.show(adjust[s.key])}</span>
                </div>
                <Slider value={adjust[s.key]} onValueChange={(v) => setAdjust({ ...adjust, [s.key]: v })} min={s.min} max={s.max} step={s.step} ariaLabel={s.label} />
                <p className="mt-1 text-[11px] text-cw-muted">{s.helper}</p>
              </div>
            ))}
          </div>

          <Field label="Name the agent says on calls" helper="Follows the voice you pick unless you type one." htmlFor="w-say">
            <Input id="w-say" value={spokenName ?? voice?.name ?? ""} onChange={(e) => setSpokenName(e.target.value)} placeholder="Pick a voice first" />
          </Field>
        </div>
      )}

      {step === 3 && (
        <div className="space-y-3 text-sm">
          {[
            ["Agent", name],
            ["Organization", orgName ?? "—"],
            ["Language", `${LANGS.find((l) => l.value === language)?.label}${natural ? ", natural spoken" : ""}`],
            ["Voice", voice ? `${voice.name} (${voice.gender}), speed ${adjust.pace.toFixed(2)}x, pitch ${adjust.pitch.toFixed(2)}, loudness ${adjust.loudness.toFixed(2)}x` : "—"],
            ["Says its name as", sayName || "—"],
            ["Knowledge", `${facts.length} facts, ${files.length} files${hours ? ", hours" : ""}${location ? ", address" : ""}`],
          ].map(([k, v]) => (
            <div key={k} className="flex gap-3 border-b border-cw-border pb-2 last:border-0">
              <span className="w-36 shrink-0 text-cw-muted">{k}</span>
              <span className="flex-1 text-cw-text">{v}</span>
            </div>
          ))}
          <div className="flex items-start gap-2 rounded-cw bg-cw-surface-2 p-3 text-xs text-cw-muted">
            <Users className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
            <p>
              <b className="text-cw-text">Save as draft</b> keeps it off calls until you press Apply to live calls on AI Agents. <b className="text-cw-text">Create and apply</b> makes it live
              now. Callers reach it once a phone number is linked on Phone Numbers.
            </p>
          </div>
        </div>
      )}
    </Dialog>
  );
}
