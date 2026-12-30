"use client";

import React, { useState, useEffect, useRef } from "react";
import {
  X,
  Phone,
  Play,
  Pause,
  Download,
  Clock,
  Sparkles,
  Bot,
  User,
  CheckCircle2,
  AlertCircle,
  FileText,
  Volume2,
  Calendar,
  Layers,
  ChevronRight,
  ShieldCheck,
  RotateCcw,
  Tag,
  Check,
} from "lucide-react";
import { useAuth } from "@/context/AuthContext";
import { callsApi } from "@/lib/api/callsApi";
import { CallDetailResponse, CallResponse, CallSummaryResponse } from "@/types/backend";
import { RecentCallRecord } from "@/types/dashboard";

interface CallDrawerProps {
  call: (CallResponse | RecentCallRecord | Record<string, unknown>) | null;
  isOpen: boolean;
  onClose: () => void;
}

export default function CallDrawer({ call, isOpen, onClose }: CallDrawerProps) {
  const { activeOrg } = useAuth();
  const orgId = activeOrg?.organization_id || activeOrg?.id;
  const [callDetails, setCallDetails] = useState<CallDetailResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [fetchError, setFetchError] = useState<string | null>(null);

  // Audio Player State
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [currentTime, setCurrentTime] = useState<number>(0);
  const [duration, setDuration] = useState<number>(0);
  const [playbackSpeed, setPlaybackSpeed] = useState<1 | 1.5 | 2>(1);

  // Active Tab
  const [activeTab, setActiveTab] = useState<"transcript" | "summary" | "lead" | "telemetry">("transcript");

  const callId = call && "id" in call && typeof call.id === "string" ? call.id : "";

  // Track drawer open/close
  const [prevOpen, setPrevOpen] = useState(isOpen);
  if (isOpen !== prevOpen) {
    setPrevOpen(isOpen);
    if (!isOpen) {
      setCallDetails(null);
      setIsPlaying(false);
      setLoading(false);
      setFetchError(null);
    } else if (callId && orgId) {
      setLoading(true);
      setFetchError(null);
    }
  }

  // Fetch full call details on open
  useEffect(() => {
    if (!isOpen || !callId || !orgId) {
      return;
    }

    let isMounted = true;

    callsApi
      .getCallDetails(orgId, callId)
      .then((data) => {
        if (isMounted) {
          setCallDetails(data);
          setLoading(false);
        }
      })
      .catch((err) => {
        if (isMounted) {
          console.warn("[CallDrawer] Failed to fetch full call details, using provided summary:", err);
          setFetchError(err.message || "Failed to load complete call record.");
          setLoading(false);
        }
      });

    return () => {
      isMounted = false;
      if (audioRef.current) {
        audioRef.current.pause();
      }
    };
  }, [isOpen, callId, orgId]);

  if (!isOpen || !call) return null;

  // Use fetched details or fallback to call prop
  const currentRecord = (callDetails || call || {}) as Record<string, unknown>;
  const callerNumber = String(currentRecord.caller_number || currentRecord.contactNumber || "Unknown Caller");
  const receiverNumber = String(currentRecord.receiver_number || "Institution Line");
  const durationSec = Number(currentRecord.duration_seconds || currentRecord.durationSeconds || 0);
  const formattedDuration = `${Math.floor(durationSec / 60)}m ${durationSec % 60}s`;
  const status = String(currentRecord.status || "completed");
  const rawRecordingUrl = (currentRecord.recording_url || currentRecord.audioRecordingUrl || null) as string | null;
  const recordingUrl = rawRecordingUrl
    ? (orgId && callId
        ? callsApi.getRecordingStreamUrl(orgId, callId)
        : null)
    : null;
  const transcripts = (Array.isArray(currentRecord.transcripts) ? currentRecord.transcripts : []) as Array<Record<string, unknown>>;
  const summary = (currentRecord.summary || null) as CallSummaryResponse | null;
  const metadata = (currentRecord.metadata || {}) as Record<string, unknown>;

  // Audio Handlers
  const togglePlayAudio = () => {
    if (!audioRef.current || !recordingUrl) return;

    if (isPlaying) {
      audioRef.current.pause();
      setIsPlaying(false);
    } else {
      audioRef.current
        .play()
        .then(() => setIsPlaying(true))
        .catch((err) => {
          console.warn("[Audio] Playback failed:", err);
          setIsPlaying(false);
        });
    }
  };

  const handleAudioTimeUpdate = () => {
    if (audioRef.current) {
      setCurrentTime(audioRef.current.currentTime);
    }
  };

  const handleAudioLoadedMetadata = () => {
    if (audioRef.current) {
      setDuration(audioRef.current.duration);
    }
  };

  const handleSeek = (e: React.ChangeEvent<HTMLInputElement>) => {
    const newTime = parseFloat(e.target.value);
    setCurrentTime(newTime);
    if (audioRef.current) {
      audioRef.current.currentTime = newTime;
    }
  };

  const changeSpeed = (spd: 1 | 1.5 | 2) => {
    setPlaybackSpeed(spd);
    if (audioRef.current) {
      audioRef.current.playbackRate = spd;
    }
  };

  const formatAudioTime = (sec: number) => {
    if (isNaN(sec) || !isFinite(sec)) return "00:00";
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/40 backdrop-blur-xs transition-opacity animate-in fade-in duration-200">
      <div className="relative w-full max-w-xl bg-white text-[#1A1A1A] h-full shadow-2xl flex flex-col font-sans border-l border-black/[0.08] animate-in slide-in-from-right duration-300">
        {/* Top Header */}
        <div className="p-5 border-b border-black/[0.06] bg-[#FAF3E4]/40 flex items-center justify-between shrink-0">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-2xl bg-[#C9A7F5] text-[#3B0764] flex items-center justify-center font-bold text-sm shadow-2xs">
              <Phone className="w-5 h-5 stroke-[2]" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h3 className="font-bold text-sm text-[#1A1A1A]">{callerNumber}</h3>
                <span
                  className={`text-[11px] font-semibold px-2.5 py-0.5 rounded-full ${
                    status === "completed"
                      ? "bg-[#C1F2D5] text-[#065F46]"
                      : status === "in_progress"
                      ? "bg-amber-100 text-amber-800 animate-pulse"
                      : "bg-slate-100 text-slate-700"
                  }`}
                >
                  {status}
                </span>
                <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200/60 uppercase">
                  {String(currentRecord.direction || "inbound")}
                </span>
              </div>
              <p className="text-xs text-black/55 mt-0.5">
                DID: {receiverNumber} • Duration: {formattedDuration}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <button
              onClick={onClose}
              className="p-1.5 rounded-full text-black/50 hover:text-black hover:bg-black/5 transition-colors cursor-pointer"
              aria-label="Close call drawer"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>

        {/* Real HTML5 Audio Player Bar */}
        <div className="p-4 bg-white border-b border-black/[0.06] flex flex-col gap-2 shrink-0">
          {recordingUrl ? (
            <>
              <audio
                ref={audioRef}
                src={recordingUrl}
                onTimeUpdate={handleAudioTimeUpdate}
                onLoadedMetadata={handleAudioLoadedMetadata}
                onEnded={() => setIsPlaying(false)}
                preload="metadata"
              />
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-3">
                  <button
                    onClick={togglePlayAudio}
                    className="w-9 h-9 rounded-full bg-[#111111] hover:bg-black text-white flex items-center justify-center shadow-xs transition-colors cursor-pointer"
                    aria-label={isPlaying ? "Pause recording" : "Play recording"}
                  >
                    {isPlaying ? <Pause className="w-4 h-4 fill-white" /> : <Play className="w-4 h-4 fill-white ml-0.5" />}
                  </button>
                  <div>
                    <p className="text-xs font-bold text-[#1A1A1A]">Carrier Call Recording</p>
                    <p className="text-[11px] text-black/55">
                      {formatAudioTime(currentTime)} / {formatAudioTime(duration || durationSec)}
                    </p>
                  </div>
                </div>

                <div className="flex items-center gap-1.5">
                  {([1, 1.5, 2] as const).map((spd) => (
                    <button
                      key={spd}
                      onClick={() => changeSpeed(spd)}
                      className={`px-2 py-0.5 text-[11px] font-semibold rounded-full transition-colors cursor-pointer ${
                        playbackSpeed === spd
                          ? "bg-[#111111] text-white shadow-2xs"
                          : "bg-[#FAF3E4] text-black/60 border border-black/[0.06] hover:text-black"
                      }`}
                    >
                      {spd}x
                    </button>
                  ))}
                  <a
                    href={recordingUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    download
                    className="p-1.5 rounded-full text-black/50 hover:text-black hover:bg-black/5 transition-colors"
                    title="Download Audio Recording"
                  >
                    <Download className="w-3.5 h-3.5" />
                  </a>
                </div>
              </div>

              {/* Seek Slider Bar */}
              <input
                type="range"
                min="0"
                max={duration || durationSec || 1}
                step="0.1"
                value={currentTime}
                onChange={handleSeek}
                className="w-full h-1.5 bg-slate-200 rounded-lg appearance-none cursor-pointer accent-[#111111]"
              />
            </>
          ) : (
            <div className="flex items-center justify-between py-1 text-xs text-slate-500">
              <div className="flex items-center gap-2">
                <Volume2 className="w-4 h-4 text-slate-400" />
                <span>Audio recording is processing or not available for this call.</span>
              </div>
            </div>
          )}
        </div>

        {/* Tab Navigation */}
        <div className="px-5 py-2.5 border-b border-black/[0.06] bg-[#FAF3E4]/30 flex items-center gap-2 overflow-x-auto scrollbar-none text-xs font-medium shrink-0">
          <button
            onClick={() => setActiveTab("transcript")}
            className={`px-3.5 py-1.5 rounded-full transition-all whitespace-nowrap cursor-pointer text-xs ${
              activeTab === "transcript"
                ? "bg-[#111111] text-white font-semibold shadow-xs"
                : "bg-white text-black/60 hover:text-black border border-black/[0.06]"
            }`}
          >
            Transcript ({transcripts.length})
          </button>
          <button
            onClick={() => setActiveTab("summary")}
            className={`px-3.5 py-1.5 rounded-full transition-all whitespace-nowrap cursor-pointer text-xs ${
              activeTab === "summary"
                ? "bg-[#111111] text-white font-semibold shadow-xs"
                : "bg-white text-black/60 hover:text-black border border-black/[0.06]"
            }`}
          >
            AI Summary {summary ? "✓" : ""}
          </button>
          <button
            onClick={() => setActiveTab("lead")}
            className={`px-3.5 py-1.5 rounded-full transition-all whitespace-nowrap cursor-pointer text-xs ${
              activeTab === "lead"
                ? "bg-[#111111] text-white font-semibold shadow-xs"
                : "bg-white text-black/60 hover:text-black border border-black/[0.06]"
            }`}
          >
            Captured Lead
          </button>
          <button
            onClick={() => setActiveTab("telemetry")}
            className={`px-3.5 py-1.5 rounded-full transition-all whitespace-nowrap cursor-pointer text-xs ${
              activeTab === "telemetry"
                ? "bg-[#111111] text-white font-semibold shadow-xs"
                : "bg-white text-black/60 hover:text-black border border-black/[0.06]"
            }`}
          >
            Telemetry
          </button>
        </div>

        {/* Content Body */}
        <div className="flex-1 overflow-y-auto p-5 space-y-4">
          {loading && (
            <div className="py-12 text-center space-y-2">
              <div className="w-6 h-6 border-2 border-slate-900 border-t-transparent rounded-full animate-spin mx-auto" />
              <p className="text-xs text-slate-500 font-medium">Loading call details from backend...</p>
            </div>
          )}

          {fetchError && !loading && (
            <div className="p-3 bg-amber-50 border border-amber-200 rounded-xl text-xs text-amber-800 flex items-center gap-2">
              <AlertCircle className="w-4 h-4 shrink-0 text-amber-600" />
              <span>{fetchError}</span>
            </div>
          )}

          {/* TAB 1: TRANSCRIPT */}
          {!loading && activeTab === "transcript" && (
            <div className="space-y-3.5">
              {transcripts.length === 0 ? (
                <div className="py-16 text-center space-y-2">
                  <FileText className="w-8 h-8 text-slate-300 mx-auto" />
                  <p className="text-sm font-semibold text-slate-700">No Transcript Recorded</p>
                  <p className="text-xs text-slate-500 max-w-xs mx-auto">
                    The conversation had no finalized speech recognition turns or was disconnected immediately.
                  </p>
                </div>
              ) : (
                transcripts.map((turn, idx) => {
                  const isAgent = turn.speaker === "agent";
                  const offsetMs = typeof turn.audio_timestamp_offset_ms === "number" ? turn.audio_timestamp_offset_ms : 0;
                  const offsetSec = offsetMs ? Math.round(offsetMs / 1000) : 0;
                  const timeLabel = formatAudioTime(offsetSec);
                  const turnText = String(turn.message || turn.text || turn.content || "");

                  return (
                    <div
                      key={String(turn.id || idx)}
                      className={`flex gap-3 text-xs leading-relaxed ${isAgent ? "justify-start" : "justify-end"}`}
                    >
                      {isAgent && (
                        <div className="w-7 h-7 rounded-xl bg-[#FFF4ED] border border-[#FF6B08]/20 text-[#FF6B08] flex items-center justify-center shrink-0 shadow-2xs">
                          <Bot className="w-3.5 h-3.5" />
                        </div>
                      )}

                      <div
                        className={`max-w-[82%] rounded-2xl p-3.5 shadow-2xs ${
                          isAgent
                            ? "bg-[#FAF3E4]/70 border border-black/[0.06] text-[#1A1A1A] rounded-tl-sm"
                            : "bg-[#111111] text-white rounded-tr-sm"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-3 mb-1">
                          <span className={`text-[10px] font-bold ${isAgent ? "text-[#FF6B08]" : "text-[#FFA98B]"}`}>
                            {isAgent ? "Maya (AI Assistant)" : "Caller"}
                          </span>
                          <span className={`text-[10px] font-mono ${isAgent ? "text-black/40" : "text-white/60"}`}>
                            {timeLabel}
                          </span>
                        </div>
                        <p className="font-normal text-[13px]">{turnText}</p>
                      </div>

                      {!isAgent && (
                        <div className="w-7 h-7 rounded-xl bg-[#FAF3E4] border border-black/[0.08] text-[#1A1A1A] flex items-center justify-center shrink-0 shadow-2xs">
                          <User className="w-3.5 h-3.5" />
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}

          {/* TAB 2: AI SUMMARY */}
          {!loading && activeTab === "summary" && (
            <div className="space-y-4">
              {summary ? (
                <>
                  <div className="p-4 rounded-2xl bg-[#FAF5E9] border border-[#E9E1D4] space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-bold uppercase tracking-wider text-slate-600 flex items-center gap-1.5">
                        <Sparkles className="w-3.5 h-3.5 text-amber-600" />
                        <span>AI Executive Summary</span>
                      </span>
                      {summary.sentiment && (
                        <span
                          className={`text-[11px] font-bold px-2.5 py-0.5 rounded-full capitalize ${
                            summary.sentiment === "positive"
                              ? "bg-emerald-100 text-emerald-800"
                              : summary.sentiment === "negative"
                              ? "bg-rose-100 text-rose-800"
                              : "bg-slate-100 text-slate-800"
                          }`}
                        >
                          {String(summary.sentiment)} Sentiment
                        </span>
                      )}
                    </div>
                    <p className="text-sm text-slate-800 leading-relaxed font-normal">{String(summary.summary || summary.summary_text || "")}</p>
                  </div>

                  {summary.intent && (
                    <div className="p-3 bg-white rounded-xl border border-slate-200 text-xs">
                      <span className="text-slate-500 font-medium">Caller Intent: </span>
                      <strong className="text-slate-900 capitalize">{String(summary.intent).replace(/_/g, " ")}</strong>
                    </div>
                  )}

                  {Array.isArray(summary.key_topics) && summary.key_topics.length > 0 && (
                    <div className="space-y-2">
                      <span className="text-xs font-bold text-slate-700">Topics Discussed:</span>
                      <div className="flex flex-wrap gap-1.5">
                        {summary.key_topics.map((top: string, i: number) => (
                          <span
                            key={i}
                            className="text-xs font-medium bg-slate-100 text-slate-700 px-2.5 py-1 rounded-lg border border-slate-200"
                          >
                            #{top}
                          </span>
                        ))}
                      </div>
                    </div>
                  )}

                  {Array.isArray(summary.action_items) && summary.action_items.length > 0 && (
                    <div className="space-y-2">
                      <span className="text-xs font-bold text-slate-700">Action Items & Commitments:</span>
                      <div className="space-y-1.5">
                        {summary.action_items.map((act: string, i: number) => (
                          <div
                            key={i}
                            className="flex items-start gap-2 text-xs p-2.5 rounded-xl bg-white border border-slate-200"
                          >
                            <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
                            <span className="text-slate-800">{act}</span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              ) : (
                <div className="py-16 text-center space-y-2">
                  <Sparkles className="w-8 h-8 text-amber-300 mx-auto" />
                  <p className="text-sm font-semibold text-slate-700">Summary Not Available</p>
                  <p className="text-xs text-slate-500 max-w-xs mx-auto">
                    The call was brief or has not been processed through the post-call intelligence pipeline.
                  </p>
                </div>
              )}
            </div>
          )}

          {/* TAB 3: CAPTURED LEAD */}
          {!loading && activeTab === "lead" && (
            <div className="space-y-3">
              {metadata?.lead_id || metadata?.extracted_name || metadata?.course ? (
                <div className="space-y-2.5">
                  <div className="p-4 rounded-2xl bg-white border border-slate-200 space-y-3">
                    <div className="flex items-center justify-between">
                      <h4 className="text-xs font-bold uppercase tracking-wider text-slate-600">Captured Prospect</h4>
                      <span className="text-[11px] font-bold px-2.5 py-0.5 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200">
                        {String(metadata.interest_level || "Qualified")}
                      </span>
                    </div>

                    <div className="grid grid-cols-2 gap-3 text-xs">
                      <div>
                        <span className="text-slate-400 block text-[11px]">Prospect Name</span>
                        <strong className="text-slate-800 text-sm">
                          {String(metadata.extracted_name || metadata.lead_name || "Prospective Student")}
                        </strong>
                      </div>
                      <div>
                        <span className="text-slate-400 block text-[11px]">Phone</span>
                        <strong className="text-slate-800 font-mono">{callerNumber}</strong>
                      </div>
                      <div>
                        <span className="text-slate-400 block text-[11px]">Interested Course</span>
                        <strong className="text-slate-800">{String(metadata.course || "General Admission")}</strong>
                      </div>
                      <div>
                        <span className="text-slate-400 block text-[11px]">Captured Via</span>
                        <strong className="text-slate-800">Inbound Voice AI</strong>
                      </div>
                    </div>
                  </div>
                </div>
              ) : (
                <div className="py-16 text-center space-y-2">
                  <User className="w-8 h-8 text-slate-300 mx-auto" />
                  <p className="text-sm font-semibold text-slate-700">No Lead Extracted</p>
                  <p className="text-xs text-slate-500 max-w-xs mx-auto">
                    No student identity or course interest details were captured during this call session.
                  </p>
                </div>
              )}
            </div>
          )}

          {/* TAB 4: TELEMETRY */}
          {!loading && activeTab === "telemetry" && (
            <div className="space-y-3 text-xs">
              <div className="p-4 rounded-2xl bg-white border border-slate-200 space-y-2.5">
                <h4 className="text-xs font-bold uppercase tracking-wider text-slate-600">Carrier Session Telemetry</h4>
                <div className="space-y-2 text-slate-700">
                  <div className="flex justify-between py-1 border-b border-slate-100">
                    <span className="text-slate-400">Provider Call SID:</span>
                    <span className="font-mono font-medium">{String(currentRecord.provider_call_id || currentRecord.id || "—")}</span>
                  </div>
                  <div className="flex justify-between py-1 border-b border-slate-100">
                    <span className="text-slate-400">Started At:</span>
                    <span>{currentRecord.started_at ? new Date(String(currentRecord.started_at)).toLocaleString() : "—"}</span>
                  </div>
                  <div className="flex justify-between py-1 border-b border-slate-100">
                    <span className="text-slate-400">Ended At:</span>
                    <span>{currentRecord.ended_at ? new Date(String(currentRecord.ended_at)).toLocaleString() : "—"}</span>
                  </div>
                  <div className="flex justify-between py-1 border-b border-slate-100">
                    <span className="text-slate-400">Disconnect Reason:</span>
                    <span className="capitalize">{String(currentRecord.disconnect_reason || "Normal Hangup")}</span>
                  </div>
                  <div className="flex justify-between py-1">
                    <span className="text-slate-400">Human Transfer:</span>
                    <span>{currentRecord.transferred_to_human ? "Yes" : "No"}</span>
                  </div>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
