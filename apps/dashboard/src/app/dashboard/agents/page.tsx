"use client";

import type { AgentConfigVersionResponse } from "@/types/platform";
import {useNumbers} from "@/lib/query/hooks";
import {useQueryClient} from "@tanstack/react-query";
import React, { useState, useEffect, useCallback, useRef } from "react";
import Link from "next/link";
import {
  Bot,
  Plus,
  Play,
  Pause,
  Volume2,
  CheckCircle2,
  AlertCircle,
  Save,
  Rocket,
  Archive,
  History,
  PhoneForwarded,
  Sliders,
  Globe,
  Clock,
  Loader2,
  X,
  RefreshCw,
} from "lucide-react";
import { useAuth } from "@/context/AuthContext";
import {VoiceLibrary} from "@/components/dashboard/voice/VoiceLibrary";
import { agentsApi, type VoiceItemResponse } from "@/lib/api/agentsApi";
import {

  AgentResponse,
} from "@/types/backend";

const LANGUAGE_OPTIONS = [
  { code: "en-IN", label: "English (India)" },
  { code: "te-IN", label: "Telugu (తెలుగు)" },
  { code: "hi-IN", label: "Hindi (हिन्दी)" },
  { code: "ta-IN", label: "Tamil (தமிழ்)" },
  { code: "kn-IN", label: "Kannada (ಕನ್ನಡ)" },
];

const ROLE_OPTIONS = [
  { value: "receptionist", label: "AI Receptionist" },
  { value: "admissions", label: "Admissions Counselor" },
  { value: "support", label: "Customer Support" },
  { value: "appointment", label: "Appointment Desk" },
  { value: "real_estate", label: "Real Estate Concierge" },
];

export default function AgentsPage() {
  const { activeOrg } = useAuth();
  const orgId = activeOrg?.organization_id || activeOrg?.id;

  const [agents, setAgents] = useState<AgentResponse[]>([]);
  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null);
  const numbers=useNumbers();
  const client=useQueryClient();
  const [filter,setFilter]=useState("All Agents");
  const route=(id:string)=>numbers.data?.filter(n=>n.agent_id===id && n.assignment_active && n.status==="active").map(n=>n.number).join(", ") || (numbers.isError ? "Route unavailable" : numbers.isLoading ? "Checking…" : "Unassigned in this workspace");
  const [versions, setVersions] = useState<AgentConfigVersionResponse[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [isSaving, setIsSaving] = useState(false);
  const [isPublishing, setIsPublishing] = useState(false);
  const [isPreviewingVoice, setIsPreviewingVoice] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [noticeMessage, setNoticeMessage] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<"prompt" | "voice" | "handoff" | "versions"|"overview"|"languages"|"knowledge">("overview");

  // Create Agent Modal
  const [createOpen, setCreateOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [newRole, setNewRole] = useState("receptionist");
  const [newDescription, setNewDescription] = useState("");
  const [isCreating, setIsCreating] = useState(false);

  // Editable Agent + Config state
  const [agentName, setAgentName] = useState("");
  const [agentRole, setAgentRole] = useState("receptionist");
  const [agentDescription, setAgentDescription] = useState("");
  const [systemPrompt, setSystemPrompt] = useState("");
  const [welcomeMessage, setWelcomeMessage] = useState("");
  const [fallbackInstructions, setFallbackInstructions] = useState("");
  const [primaryLanguage, setPrimaryLanguage] = useState("en-IN");
  const [supportedLanguages, setSupportedLanguages] = useState<string[]>(["en-IN", "te-IN"]);
  const [catalog,setCatalog]=useState<VoiceItemResponse[]>([]);
  const [premium,setPremium]=useState<VoiceItemResponse[]>([]);
  const [premiumError,setPremiumError]=useState(false);
  const [revision,retryLibrary]=useState(0);
  const [playing,setPlaying]=useState("");
  const [audition,setAudition]=useState("");
  const sequence=useRef(0);
  const voices=[...catalog,...premium];
  const voiceName=(id?:string)=>voices.find(v=>v.id===id)?.name || (id?.startsWith("elevenlabs:")?"Premium voice":id||"Unconfigured");
  const premiumEnabled = !!premium[0]?.enabled_agent_ids?.includes(selectedAgentId || "") || numbers.data?.some(n=>n.agent_id===selectedAgentId && n.assignment_active && n.plan==="premium") === true;
  useEffect(()=>{
    if(!orgId)return;
    let active=true;
    setPremiumError(false);
    agentsApi.listPremiumVoices(orgId).then(rows=>{if(active)setPremium(rows)}).catch(()=>{if(active)setPremiumError(true)});
    return ()=>{active=false};
  },[orgId,revision]);
  useEffect(() => {
    if (!orgId) return;
    let active = true;
    agentsApi.listVoices(orgId).then(rows => { if (active) setCatalog(rows); })
      .catch(() => { if (active) setErrorMessage("Voice library unavailable. Refresh to retry."); });
    return () => { active = false; };
  }, [orgId]);
  const [voiceId, setVoiceId] = useState("ishita");
  const [ttsProvider, setTtsProvider] = useState("sarvam");
  const [sttProvider, setSttProvider] = useState("sarvam");
  const [llmProvider, setLlmProvider] = useState("sarvam");
  const [llmModel, setLlmModel] = useState("sarvam-m");
  const [voiceSpeed, setVoiceSpeed] = useState(1.0);
  const [vadSilenceMs, setVadSilenceMs] = useState(800);
  const [allowBargeIn, setAllowBargeIn] = useState(true);
  const [maxDurationSec, setMaxDurationSec] = useState(600);
  const [handoffEnabled, setHandoffEnabled] = useState(true);
  const [handoffNumber, setHandoffNumber] = useState("");
  const [openTime, setOpenTime] = useState("09:00");
  const [closeTime, setCloseTime] = useState("18:00");
  const [previewSampleText, setPreviewSampleText] = useState(
    "Hello! Thank you for calling. How can I assist you today?"
  );

  const audioRef = useRef<HTMLAudioElement | null>(null);

  useEffect(()=>{
    setPlaying(""); setIsPreviewingVoice(false);
    return ()=>{sequence.current++;audioRef.current?.pause();audioRef.current=null};
  },[selectedAgentId,orgId]);
  const selectedAgent = agents.find((a) => a.id === selectedAgentId) || null;

  const showNotice = (msg: string) => {
    setNoticeMessage(msg);
    setTimeout(() => setNoticeMessage(null), 5000);
  };

  const hydrateFormFromAgent = useCallback((agent: AgentResponse | null) => {
    if (!agent) return;
    const cfg = agent.config;
    const custom = (cfg?.custom_settings || {}) as Record<string, unknown>;
    const hours = (cfg?.operating_hours || {}) as Record<string, { open?: string; close?: string }>;

    setAgentName(agent.name);
    setAgentRole(String(custom.role || "receptionist"));
    setAgentDescription(agent.description || "");
    setSystemPrompt(cfg?.system_prompt || "");
    setWelcomeMessage(cfg?.welcome_message || "");
    setFallbackInstructions(String(custom.fallback_instructions || ""));
    setPrimaryLanguage(cfg?.primary_language || cfg?.language_code || "en-IN");
    setSupportedLanguages(
      Array.isArray(cfg?.supported_languages) && cfg.supported_languages.length > 0
        ? cfg.supported_languages
        : ["en-IN", "te-IN"]
    );
    setAudition("");
    setVoiceId(cfg?.voice_id || "ishita");
    setTtsProvider(cfg?.voice_id?.startsWith("elevenlabs:")?"elevenlabs":"sarvam");
    setSttProvider(String(custom.stt_provider || cfg?.stt_provider || "sarvam"));
    setLlmProvider(String(custom.llm_provider || cfg?.llm_provider || "sarvam"));
    setLlmModel(String(custom.llm_model || cfg?.llm_model || "sarvam-m"));
    setVoiceSpeed(Number(cfg?.voice_speed ?? 1.0));
    setVadSilenceMs(Number(cfg?.vad_silence_threshold_ms ?? 800));
    setAllowBargeIn(Boolean(cfg?.allow_barge_in ?? true));
    setMaxDurationSec(Number(cfg?.max_call_duration_seconds ?? 600));
    setHandoffEnabled(Boolean(cfg?.human_handoff_enabled ?? true));
    setHandoffNumber(cfg?.human_handoff_number || "");
    setOpenTime(String(cfg?.operating_hours?.start_time || "") || hours.mon?.open || "09:00");
    setCloseTime(String(cfg?.operating_hours?.end_time || "") || hours.mon?.close || "18:00");
    setPreviewSampleText(cfg?.welcome_message || "");
  }, []);

  const loadAgents = useCallback(async () => {
    if (!orgId) return;
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const list = await agentsApi.listAgents(orgId);
      setAgents(list);
      if (list.length > 0) {
        const nextSelected =
          (selectedAgentId && list.find((a) => a.id === selectedAgentId)) || list.find(a=>a.id===new URLSearchParams(window.location.search).get("agent")) || list[0];
        setSelectedAgentId(nextSelected.id);
        hydrateFormFromAgent(nextSelected);
      } else {
        setSelectedAgentId(null);
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : (err as { message?: string })?.message || "Failed to load agents.";
      setErrorMessage(msg);
    } finally {
      setIsLoading(false);
    }
  }, [orgId, selectedAgentId, hydrateFormFromAgent]);



  useEffect(() => {
    void loadAgents();
  }, [orgId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (selectedAgent) {
      hydrateFormFromAgent(selectedAgent);

    }
  }, [selectedAgentId]); // eslint-disable-line react-hooks/exhaustive-deps

  const [removing,setRemoving]=useState(false);
  async function removeAgent(agent:AgentResponse) {
    if(!orgId || removing) return;
    if(numbers.data?.some(n=>n.agent_id===agent.id && n.assignment_active)){
      setErrorMessage("Reassign this agent's phone number in Phone Numbers before deleting.");
      return;
    }
    if(!window.confirm("Delete "+agent.name+" from "+activeOrg?.organization_name+"? The agent will be deactivated and hidden. Past calls and documents will be kept.")) return;
    setRemoving(true);
    setErrorMessage(null);
    try {
      await agentsApi.deleteAgent(orgId,agent.id);
      const remaining=agents.filter(a=>a.id!==agent.id);
      setAgents(remaining);
      if(agent.id===selectedAgentId)setSelectedAgentId(remaining[0]?.id || null);
      void client.invalidateQueries();
      showNotice("Removed "+agent.name+".");
    } catch(err){setErrorMessage(err instanceof Error?err.message:"Could not remove this agent.");}
    finally {setRemoving(false);}
  }

  const handleCreateAgent = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!orgId || !newName.trim()) return;
    setIsCreating(true);
    setErrorMessage(null);
    try {
      const created = await agentsApi.createAgent(orgId, {
        name: newName.trim(),
        status: "draft",
        is_active: false,
        config: { system_prompt: newDescription.trim().length >= 10 ? newDescription.trim() : "Answer customer questions using the approved knowledge base.", voice_id:"ishita", custom_settings:{role:newRole} },
        description: newDescription.trim() || undefined,
      });
      setCreateOpen(false);
      setNewName("");
      setNewDescription("");
      const refreshed = await agentsApi.listAgents(orgId);
      setAgents(refreshed);
      setSelectedAgentId(created.id);
      const match = refreshed.find((a) => a.id === created.id) || created;
      hydrateFormFromAgent(match);

      showNotice(`Created agent "${created.name}" with initial v1 configuration.`);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : (err as { message?: string })?.message || "Failed to create agent.";
      setErrorMessage(msg);
    } finally {
      setIsCreating(false);
    }
  };

  const handleSaveConfig = async (publishing=false) => {
    if (!orgId || !selectedAgent) return;
    setIsSaving(true);
    setErrorMessage(null);
    try {
      const operatingHours = {
        ...(selectedAgent.config?.operating_hours || {}),
        start_time: openTime, end_time: closeTime,
      };
      const saved=await agentsApi.updateAgentConfig(orgId, selectedAgent.id, {
        system_prompt: systemPrompt,
        welcome_message: welcomeMessage || null,
        primary_language: primaryLanguage,
        supported_languages: Array.from(new Set([primaryLanguage,...supportedLanguages])),
        voice_id: voiceId,
        voice_speed: voiceSpeed,
        vad_silence_threshold_ms: vadSilenceMs,
        allow_barge_in: allowBargeIn,
        max_call_duration_seconds: maxDurationSec,
        human_handoff_enabled: handoffEnabled,
        human_handoff_number: handoffNumber.trim() || null,
        operating_hours: operatingHours,
        custom_settings: {
          role: agentRole,
          tts_provider: ttsProvider,
          stt_provider: sttProvider,
          llm_provider: llmProvider,
          llm_model: llmModel,
          fallback_instructions: fallbackInstructions,
        },
      },publishing);
      if (saved.voice_id!==voiceId || (publishing && saved.custom_settings?.status!=="published"))
        throw new Error("Voice update was not confirmed. Refresh the agent before calling.");
      setAgents(current=>current.map(a=>a.id===selectedAgent.id?{...a,config:saved,...(publishing?{is_active:true,status:"published" as const}:{})}:a));
      if (publishing) {
        setWelcomeMessage(saved.welcome_message || "");
        setPreviewSampleText(saved.welcome_message || "");
        setSystemPrompt(saved.system_prompt || "");
      }
      void client.invalidateQueries();

      if (!publishing) showNotice(
        "Configuration saved. Published agents use these settings on the next call."
      );
      return true;
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : (err as { message?: string })?.message || "Failed to save agent configuration.";
      setErrorMessage(msg);
    } finally {
      setIsSaving(false);
    }
  };

  const handlePublish = async () => {
    if (!orgId || !selectedAgent) return;
    if (audition && audition!==voiceId && !window.confirm("You previewed "+voiceName(audition)+". Publish "+voiceName(voiceId)+" for "+selectedAgent.name+"? Cancel to select a different voice.")) return;
    setIsPublishing(true);
    setErrorMessage(null);
    try {
      const started=performance.now();
      if (!(await handleSaveConfig(true))) return;
      const seconds=((performance.now()-started)/1000).toFixed(1);
      setAudition("");
      showNotice("Published "+voiceName(voiceId)+" in "+seconds+"s. New calls use this voice.");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : (err as { message?: string })?.message || "Publish validation failed.";
      setErrorMessage(msg);
    } finally {
      setIsPublishing(false);
    }
  };

  const handlePreviewVoice = async (id=voiceId) => {
    if (!orgId) return;
    const request=++sequence.current;
    audioRef.current?.pause();
    audioRef.current=null;
    setPlaying(""); setIsPreviewingVoice(false);
    if(id===playing)return;
    setPlaying(id);setIsPreviewingVoice(true);setErrorMessage(null);
    const row=voices.find(v=>v.id===id);
    const fallback=id.startsWith("elevenlabs:")&&!row?.supported_languages?.includes(primaryLanguage);
    const finish=()=>{if(sequence.current===request){setPlaying("");setIsPreviewingVoice(false)}};
    try {
      const res=await agentsApi.previewVoice(orgId,{
        voice_id:id,language_code:fallback?"en-IN":primaryLanguage,
        text:fallback?"Hello, how can I help you today?":previewSampleText.trim().slice(0,300)||"Hello, how can I help?",
        speed:id.startsWith("elevenlabs:")?1:voiceSpeed
      });
      if(sequence.current!==request)return;
      if(!res.audio_base64 || res.voice_id!==id)throw new Error("The service did not return the selected voice.");
      const audio=new Audio("data:audio/wav;base64,"+res.audio_base64);
      audioRef.current=audio;audio.onended=finish;audio.onerror=()=>{if(sequence.current===request)setErrorMessage("Audio playback failed.");finish()};
      await audio.play();
      if(sequence.current===request)setIsPreviewingVoice(false);
    }catch(err){
      if(sequence.current===request)setErrorMessage(err instanceof Error?err.message:"Voice preview failed. Try again.");
      finish();
    }
  };

  const toggleSupportedLang = (code: string) => {
    setSupportedLanguages((prev) =>
      prev.includes(code)
        ? prev.length > 1
          ? prev.filter((c) => c !== code)
          : prev
        : [...prev, code]
    );
  };

  return (
    <div className="space-y-6 font-sans text-[#1A1A1A]">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-4 pb-4 border-b border-black/[0.06]">
        <div>
          <div className="flex items-center gap-2">
            <Link href="/dashboard" className="text-xs font-semibold text-black/45 hover:text-black">
              Overview
            </Link>
            <span className="text-black/20">/</span>
            <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-[#1A1A1A] bg-[#CDF8A8] px-3 py-0.5 rounded-full">
              AI Voice Agents
            </span>
          </div>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight mt-2">
            AI Receptionist Builder &amp; Voice Configuration
          </h1>
          <p className="text-sm text-black/55 mt-1 max-w-2xl">
            Manage agents and their incoming numbers for <b>{activeOrg?.organization_name}</b>. Each workspace has its own agents, phone numbers and knowledge base.
          </p>
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          <button
            type="button"
            onClick={() => void loadAgents()}
            className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-full text-xs font-semibold bg-[#FBF7ED] border border-black/[0.08] cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
          <button
            type="button"
            onClick={() => setCreateOpen(true)}
            className="inline-flex items-center gap-2 bg-[#111111] hover:bg-black text-white text-xs font-semibold px-5 py-2.5 rounded-full cursor-pointer shadow-sm"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Create Agent</span>
          </button>
        </div>
      </div>

      {errorMessage && (
        <div className="p-3.5 rounded-2xl bg-rose-50 border border-rose-200 flex items-center justify-between text-xs text-rose-800">
          <div className="flex items-center gap-2">
            <AlertCircle className="w-4 h-4 shrink-0 text-rose-600" />
            <span>{errorMessage}</span>
          </div>
          <button onClick={() => setErrorMessage(null)} className="underline cursor-pointer">
            Dismiss
          </button>
        </div>
      )}

      {noticeMessage && (
        <div className="p-3.5 rounded-2xl bg-[#C1F2D5]/60 border border-[#16856B]/30 flex items-center gap-2 text-xs text-[#0D593F]">
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          <span>{noticeMessage}</span>
        </div>
      )}

      <div className="space-y-5">
        <div className="inline-flex rounded-full bg-black/5 p-1 text-xs gap-2">{["All Agents","Published","Drafts"].map(f=>
          <button key={f} onClick={()=>setFilter(f)} className={"rounded-full px-3 py-1.5 "+(filter===f?"bg-white shadow-sm font-semibold":"")}>{f} · {agents.filter(a=>f==="All Agents" || a.status===(f==="Published"?"published":"draft")).length}</button>)}</div>
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {isLoading && <span>Loading agents…</span>}
          {agents.filter(a=>filter==="All Agents" || a.status===(filter==="Published"?"published":"draft")).map(a=>
            <div key={a.id} className="flex flex-col gap-1"><button disabled={removing||isSaving||isPublishing} onClick={()=>setSelectedAgentId(a.id)} className={"text-left rounded-3xl p-5 border bg-gradient-to-br from-white "+(a.id===selectedAgentId?"to-indigo-100 ring-2 ring-indigo-500 shadow-md":"to-white border-black/10")}>
            <div className="flex gap-3 items-center"><Bot className="bg-indigo-500 text-white rounded-xl p-2 size-10"/><b className="truncate">{a.name}</b><span className="ml-auto text-xs capitalize">{a.status || (a.is_active?"Active":"Inactive")}</span></div>
            <div className="mt-4 pt-3 border-t border-black/5 text-xs flex justify-between gap-2 flex-wrap"><span>Voice · {voiceName(a.config?.voice_id)}</span><span>{route(a.id)}</span><span className="w-full text-slate-500">{activeOrg?.organization_name}</span></div></button>
            {["owner","admin"].includes(activeOrg?.role||"") && <button type="button" disabled={removing||isSaving||isPublishing} aria-label={"Delete "+a.name} onClick={()=>void removeAgent(a)} className="self-end text-xs text-red-700 hover:bg-red-50 rounded-full px-3 py-1.5">Delete</button>}
            </div>)}
          <button onClick={()=>setCreateOpen(true)} className="rounded-3xl border-2 border-dashed border-black/15 p-6 font-semibold text-sm"><span className="block text-2xl text-orange-500">+</span>Create New Agent</button>
        </div>

        {/* Right: Selected Agent Editor */}
        <div className="lg:col-span-8">
          {!selectedAgent ? (
            <div className="bg-white rounded-[26px] border border-black/[0.06] p-12 text-center text-xs text-slate-500">
              Select an agent or create a new AI receptionist to configure prompts, voice, and human handoff.
            </div>
          ) : (
            <div className="bg-white rounded-[26px] border border-black/[0.06] shadow-2xs overflow-hidden">
              {/* Agent Action Header */}
              <div className="p-5 sm:p-6 border-b border-black/[0.06] flex flex-wrap items-center justify-between gap-3 bg-gradient-to-r from-indigo-50 to-white">
                <div>
                  <div className="flex items-center gap-2">
                    <h2 className="text-lg font-bold">{selectedAgent.name}</h2>
                    <span className="text-[10px] font-mono bg-slate-200/80 text-slate-700 px-2 py-0.5 rounded">
                      {selectedAgent.status || (selectedAgent.is_active ? "Published" : "Draft")}
                    </span>
                  </div>
                  <p className="text-xs text-black/55 mt-0.5">
                    {activeOrg?.organization_name} · Assigned route · {route(selectedAgent.id)} · Published voice · {voiceName(selectedAgent.config?.voice_id)} · Language · {primaryLanguage}
                  </p>
                </div>

                <div className="flex items-center gap-2 flex-wrap">
                  <button type="button" disabled={isPreviewingVoice} onClick={()=>void handlePreviewVoice()} className="px-4 py-2 border border-black/10 rounded-full text-xs">{playing===voiceId?"Stop preview":"Preview voice"}</button>
                  <button
                    type="button"
                    disabled={isPublishing||isSaving||voiceId!==selectedAgent.config?.voice_id}
                    title="Use Publish Changes to assign a different voice"
                    onClick={() => void handleSaveConfig()}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-full text-xs font-semibold bg-slate-900 hover:bg-black text-white cursor-pointer disabled:opacity-60"
                  >
                    <Save className="w-3.5 h-3.5" />
                    <span>{isSaving ? "Saving..." : "Save settings"}</span>
                  </button>

                  <button
                    type="button"
                    disabled={isPublishing||isSaving}
                    onClick={() => void handlePublish()}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-full text-xs font-semibold bg-[#16856B] hover:bg-[#116b56] text-white cursor-pointer disabled:opacity-60"
                  >
                    <Rocket className="w-3.5 h-3.5" />
                    <span>{isPublishing ? "Publishing..." : "Publish Changes · "+voiceName(voiceId)}</span>
                  </button>

                </div>
              </div>

              {/* Editor Tabs */}
              <div className="flex border-b border-black/[0.06] px-4 py-2 gap-2 bg-stone-50 text-xs font-semibold overflow-x-auto">
                {[
                  {id:"overview",label:"Overview",icon:Bot},
                  { id: "prompt", label: "Instructions", icon: Bot },
                  { id: "voice", label: "Voice & Library", icon: Volume2 },
                  {id:"languages",label:"Languages",icon:Globe}, {id:"knowledge",label:"Knowledge",icon:Bot},
                  { id: "handoff", label: "Call Rules", icon: PhoneForwarded },

                ].map((tab) => {
                  const Icon = tab.icon;
                  const isActive = activeTab === tab.id;
                  return (
                    <button
                      key={tab.id}
                      type="button"
                      onClick={() => setActiveTab(tab.id as typeof activeTab)}
                      className={`rounded-full px-4 py-2 inline-flex items-center gap-1.5 border transition-colors whitespace-nowrap cursor-pointer ${
                        isActive
                          ? "bg-neutral-950 text-white"
                          : "bg-white border-black/10 text-slate-700"
                      }`}
                    >
                      <Icon className="w-3.5 h-3.5" />
                      <span>{tab.label}</span>
                    </button>
                  );
                })}
              </div>

              {/* Tab Content */}
              <div className="p-6 space-y-5">
                {activeTab==="overview" && <div className="space-y-4 text-sm">
 <div className="rounded-xl bg-stone-50 p-4 flex justify-between gap-2 flex-wrap">Changes to published agents apply to new calls after saving.<a className="underline" href="/dashboard/call-history">Open Call history →</a></div>
 <div className="grid md:grid-cols-2 gap-5">
 <section className="rounded-3xl p-6 border border-orange-200 space-y-4"><h3 className="font-bold uppercase tracking-wide text-xs">Acoustic profile</h3>
 {Object.entries({"Voice":voiceName(voiceId),"Speech provider":ttsProvider,"Voice speed":voiceSpeed,"Primary language":primaryLanguage,"Supported languages":supportedLanguages.join(", ")}).map(([k,v])=><div className="flex justify-between gap-3 border-b border-black/5 py-2" key={k}>{k}<b>{v}</b></div>)}</section>
 <section className="rounded-3xl p-6 border border-emerald-200 space-y-4"><h3 className="font-bold uppercase tracking-wide text-xs">Operational guardrails</h3>
 <p>Human handoff · {handoffEnabled ? handoffNumber || "Number required":"Off"}</p><p>Interruptions · {allowBargeIn?"Allowed":"Off"}</p><p>Call limit · {maxDurationSec} seconds</p>
 <p>Operating hours · {openTime} – {closeTime}</p><button className="rounded-full border border-emerald-300 p-2 w-full text-emerald-800" onClick={()=>setActiveTab("handoff")}>Edit call rules →</button></section></div></div>}
                {activeTab==="knowledge" && <div className="text-sm space-y-4"><a className="underline" href="/dashboard/knowledge">Manage knowledge documents →</a><p><a className="underline" href="/dashboard/phone-numbers">Assign documents to a phone number →</a></p></div>}
                {activeTab === "prompt" && (
                  <>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                      <div>
                        <label className="block text-xs font-bold mb-1.5">Agent Name</label>
                        <input
                          type="text"
                          value={agentName}
                          readOnly title="Name is read-only"
                          className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                        />
                      </div>
                      <div>
                        <label className="block text-xs font-bold mb-1.5">Business Role</label>
                        <select
                          value={agentRole}
                          onChange={(e) => setAgentRole(e.target.value)}
                          className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                        >
                          {ROLE_OPTIONS.map((r) => (
                            <option key={r.value} value={r.value}>
                              {r.label}
                            </option>
                          ))}
                        </select>
                      </div>
                    </div>

                    <div>
                      <label className="block text-xs font-bold mb-1.5">Description / Personality</label>
                      <input
                        type="text"
                        value={agentDescription}
                        readOnly title="Description is read-only"
                        placeholder="Warm, polite, concise receptionist for inbound inquiries"
                        className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                      />
                    </div>

                    <div>
                      <label className="block text-xs font-bold mb-1.5">Welcome Greeting Message</label>
                      <input
                        type="text"
                        value={welcomeMessage}
                        onChange={(e) => setWelcomeMessage(e.target.value)}
                        placeholder="Namaste! Thank you for calling. How may I assist you today?"
                        className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                      />
                    </div>

                    <div>
                      <label className="block text-xs font-bold mb-1.5">
                        System Prompt (Propagated to Voice Engine LLM)
                      </label>
                      <textarea
                        rows={7}
                        value={systemPrompt}
                        onChange={(e) => setSystemPrompt(e.target.value)}
                        placeholder="Define your receptionist's exact behavior, tone, business facts, and escalation rules..."
                        className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl font-mono leading-relaxed"
                      />
                    </div>

                    <div>
                      <label className="block text-xs font-bold mb-1.5">Fallback Instructions</label>
                      <textarea
                        rows={2}
                        value={fallbackInstructions}
                        onChange={(e) => setFallbackInstructions(e.target.value)}
                        placeholder="If unsure or if caller asks for a human staff member, apologize politely and trigger human handoff."
                        className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                      />
                    </div>
                  </>
                )}

                {activeTab === "languages" && (
                  <>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                      <div>
                        <label className="block text-xs font-bold mb-1.5 flex items-center gap-1.5">
                          <Globe className="w-3.5 h-3.5" /> Primary Language
                        </label>
                        <select
                          value={primaryLanguage}
                          onChange={(e) => setPrimaryLanguage(e.target.value)}
                          className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                        >
                          {LANGUAGE_OPTIONS.map((l) => (
                            <option key={l.code} value={l.code}>
                              {l.label}
                            </option>
                          ))}
                        </select>
                      </div>

                    </div>

                    <div>
                      <label className="block text-xs font-bold mb-2">Supported Call Languages</label>
                      <div className="flex flex-wrap gap-2">
                        {LANGUAGE_OPTIONS.map((l) => {
                          const enabled = supportedLanguages.includes(l.code);
                          return (
                            <button
                              key={l.code}
                              type="button"
                              onClick={() => toggleSupportedLang(l.code)}
                              className={`px-3 py-1.5 rounded-full text-xs font-semibold cursor-pointer ${
                                enabled
                                  ? "bg-[#111111] text-white"
                                  : "bg-[#FBF7ED] text-black/60 border border-black/[0.08]"
                              }`}
                            >
                              {l.label}
                            </button>
                          );
                        })}
                      </div>
                    </div>

                  </>
                )}
                {activeTab==="voice" && (<>
                    {audition && audition!==voiceId && <p role="status" className="text-xs text-slate-600">Previewing {voiceName(audition)} only. Select the voice by name to change it.</p>}
                    <p className="text-sm font-medium">Spoken name after publishing · {voiceName(voiceId).split(" - ")[0]}</p>
                    <VoiceLibrary key={selectedAgent.id} scope={orgId+"-"+selectedAgent.id} voices={voices} selected={voiceId} choose={v=>{sequence.current++;audioRef.current?.pause();setPlaying("");setIsPreviewingVoice(false);setAudition("");setVoiceId(v.id);setTtsProvider(v.provider);setNoticeMessage(null)}} preview={id=>{setAudition(id===voiceId?"":id);setNoticeMessage(null);void handlePreviewVoice(id)}} playing={playing} loading={isPreviewingVoice} busy={isSaving||isPublishing} primary={primaryLanguage} premiumEnabled={premiumEnabled} unavailable={premiumError} retry={()=>retryLibrary(n=>n+1)}/>
                    {voiceId!==selectedAgent.config?.voice_id && <p role="status" className="text-sm text-amber-900">Unsaved voice · {voiceName(voiceId)}. Publish Changes to apply it to future calls.</p>}
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                      <div><span className="block text-xs font-bold mb-1.5">Speech provider</span><p className="text-sm">{voiceId.startsWith("elevenlabs:")?"ElevenLabs":"Sarvam Bulbul v3"}</p></div>
                      <div>
                        <label className="block text-xs font-bold mb-1.5">STT Provider</label>
                        <select
                          value={sttProvider}
                          onChange={(e) => setSttProvider(e.target.value)}
                          className="w-full px-3 py-2 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                        >
                          <option value="sarvam">Sarvam Saarika</option>
                        </select>
                      </div>
                      <div>
                        <label className="block text-xs font-bold mb-1.5">LLM Provider / Model</label>
                        <input
                          type="text"
                          value={llmModel}
                          onChange={(e) => setLlmModel(e.target.value)}
                          className="w-full px-3 py-2 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                        />
                      </div>
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                      <div>
                        <label className="block text-xs font-bold mb-1.5 flex items-center justify-between">
                          <span className="inline-flex items-center gap-1">
                            <Sliders className="w-3.5 h-3.5" /> Speaking Speed
                          </span>
                          <span>{voiceSpeed.toFixed(2)}x</span>
                        </label>
                        <input
                          type="range"
                          min={0.5}
                          max={2.0}
                          step={0.05}
                          disabled={voiceId.startsWith("elevenlabs:")} value={voiceSpeed}
                          onChange={(e) => setVoiceSpeed(parseFloat(e.target.value))}
                          className="w-full"
                        />
                      </div>
                      <div>
                        <label className="block text-xs font-bold mb-1.5">
                          VAD Silence Threshold (ms)
                        </label>
                        <input
                          type="number"
                          min={200}
                          max={5000}
                          step={50}
                          value={vadSilenceMs}
                          onChange={(e) => setVadSilenceMs(parseInt(e.target.value || "800", 10))}
                          className="w-full px-3.5 py-2 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                        />
                      </div>
                    </div>

                    <div className="flex items-center justify-between p-4 rounded-2xl bg-[#FBF7ED] border border-black/[0.06]">
                      <div>
                        <div className="text-xs font-bold">Allow Caller Barge-In</div>
                        <div className="text-[11px] text-black/55">
                          Immediately stop AI TTS playback when caller begins speaking.
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        checked={allowBargeIn}
                        onChange={(e) => setAllowBargeIn(e.target.checked)}
                        className="w-4 h-4"
                      />
                    </div>

                    {/* Real Sarvam Voice Preview */}
                    <div className="p-4 rounded-2xl bg-slate-50 border border-slate-200 space-y-3">
                      <div className="text-xs font-bold">Custom voice preview</div>
                      <div className="flex gap-2">
                        <input
                          type="text"
                          maxLength={300} value={previewSampleText}
                          onChange={(e) => setPreviewSampleText(e.target.value)}
                          className="flex-1 px-3 py-2 text-xs bg-white border border-slate-200 rounded-xl"
                        />
                        <button
                          type="button"
                          disabled={isPreviewingVoice}
                          onClick={() => void handlePreviewVoice()}
                          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-slate-950 text-white text-xs font-semibold cursor-pointer disabled:opacity-60"
                        >
                          <Volume2 className="w-3.5 h-3.5" />
                          <span>{isPreviewingVoice ? "Synthesizing..." : "Preview Voice"}</span>
                        </button>
                      </div>
                    </div>
                  </>
                )}

                {activeTab === "handoff" && (
                  <>
                    <div className="flex items-center justify-between p-4 rounded-2xl bg-[#FBF7ED] border border-black/[0.06]">
                      <div>
                        <div className="text-xs font-bold">Enable Human Staff Handoff</div>
                        <div className="text-[11px] text-black/55">
                          Allow callers to transfer to a live human counselor or reception desk via Exotel.
                        </div>
                      </div>
                      <input
                        type="checkbox"
                        checked={handoffEnabled}
                        onChange={(e) => setHandoffEnabled(e.target.checked)}
                        className="w-4 h-4"
                      />
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                      <div>
                        <label className="block text-xs font-bold mb-1.5">
                          Human Transfer Destination (E.164)
                        </label>
                        <input
                          type="tel"
                          value={handoffNumber}
                          onChange={(e) => setHandoffNumber(e.target.value)}
                          placeholder="+919876543210"
                          className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl font-mono"
                        />
                        <p className="text-[11px] text-black/45 mt-1">
                          Authoritatively resolved by backend `/resolve-handoff` before Exotel transfer.
                        </p>
                      </div>

                      <div>
                        <label className="block text-xs font-bold mb-1.5">
                          Max Call Duration (seconds)
                        </label>
                        <input
                          type="number"
                          min={60}
                          max={3600}
                          value={maxDurationSec}
                          onChange={(e) => setMaxDurationSec(parseInt(e.target.value || "600", 10))}
                          className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                        />
                      </div>
                    </div>

                    <div className="p-4 rounded-2xl bg-[#FBF7ED] border border-black/[0.06] space-y-3">
                      <div className="flex items-center gap-1.5 text-xs font-bold">
                        <Clock className="w-3.5 h-3.5" />
                        <span>Agent Operating Hours (Mon–Sat, IST)</span>
                      </div>
                      <div className="grid grid-cols-2 gap-3">
                        <div>
                          <label className="block text-[11px] text-black/55 mb-1">Opens</label>
                          <input
                            type="time"
                            value={openTime}
                            onChange={(e) => setOpenTime(e.target.value)}
                            className="w-full px-3 py-2 text-xs bg-white border border-black/[0.08] rounded-xl"
                          />
                        </div>
                        <div>
                          <label className="block text-[11px] text-black/55 mb-1">Closes</label>
                          <input
                            type="time"
                            value={closeTime}
                            onChange={(e) => setCloseTime(e.target.value)}
                            className="w-full px-3 py-2 text-xs bg-white border border-black/[0.08] rounded-xl"
                          />
                        </div>
                      </div>
                    </div>
                  </>
                )}

                {activeTab === "versions" && (
                  <div className="space-y-3">
                    {versions.length === 0 ? (
                      <p className="text-xs text-slate-500 py-4">
                        No configuration snapshots recorded yet. Save settings or Publish to create a version.
                      </p>
                    ) : (
                      versions.map((ver) => (
                        <div
                          key={ver.id}
                          className="p-4 rounded-2xl border border-black/[0.06] bg-gradient-to-r from-indigo-50 to-white flex items-center justify-between gap-3"
                        >
                          <div>
                            <div className="flex items-center gap-2">
                              <span className="font-bold text-xs">Version v{ver.version_number}</span>
                              <span
                                className={`text-[10px] font-bold uppercase px-2 py-0.5 rounded-full ${
                                  ver.status === "published"
                                    ? "bg-[#C1F2D5] text-[#0D593F]"
                                    : ver.status === "draft"
                                    ? "bg-amber-100 text-amber-800"
                                    : "bg-slate-200 text-slate-600"
                                }`}
                              >
                                {ver.status}
                              </span>
                            </div>
                            <div className="text-[11px] text-black/55 mt-1">
                              Voice: {String(ver.config_snapshot?.voice_id || "—")} • Language:{" "}
                              {String(ver.config_snapshot?.primary_language || "—")} • Created:{" "}
                              {new Date(ver.created_at).toLocaleString()}
                            </div>
                          </div>
                          <span className="text-[10px] font-mono text-black/45">
                            {ver.id.slice(0, 8)}
                          </span>
                        </div>
                      ))
                    )}
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* Create Agent Modal */}
      {createOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/25 backdrop-blur-xs">
          <div className="bg-white rounded-[28px] border border-black/[0.08] shadow-xl max-w-md w-full p-6">
            <div className="flex items-center justify-between pb-3 border-b border-black/[0.06]">
              <h3 className="text-base font-bold">Create AI Voice Agent</h3>
              <button
                type="button"
                onClick={() => setCreateOpen(false)}
                className="p-1.5 rounded-full hover:bg-slate-100 cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <form onSubmit={handleCreateAgent} className="mt-4 space-y-4">
              <div>
                <label className="block text-xs font-bold mb-1">Agent Name *</label>
                <input
                  type="text"
                  required
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="e.g. Callwise Front Desk"
                  className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                />
              </div>

              <div>
                <label className="block text-xs font-bold mb-1">Role</label>
                <select
                  value={newRole}
                  onChange={(e) => setNewRole(e.target.value)}
                  className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                >
                  {ROLE_OPTIONS.map((r) => (
                    <option key={r.value} value={r.value}>
                      {r.label}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <label className="block text-xs font-bold mb-1">Description</label>
                <textarea
                  rows={2}
                  value={newDescription}
                  onChange={(e) => setNewDescription(e.target.value)}
                  placeholder="Handles inbound inquiries in English, Telugu, and Tenglish."
                  className="w-full px-3.5 py-2.5 text-xs bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                />
              </div>

              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setCreateOpen(false)}
                  className="px-4 py-2 rounded-full text-xs font-semibold text-black/60 hover:bg-slate-100 cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={isCreating}
                  className="px-5 py-2 rounded-full text-xs font-semibold bg-[#111111] text-white cursor-pointer disabled:opacity-60"
                >
                  {isCreating ? "Creating..." : "Create Agent"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
