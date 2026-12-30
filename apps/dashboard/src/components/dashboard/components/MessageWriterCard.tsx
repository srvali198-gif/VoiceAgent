"use client";

import React, { useState } from "react";
import { Check, Copy, Loader2, PenLine, Phone, MessageCircle } from "lucide-react";
import { useAuth } from "@/context/AuthContext";
import { assistApi, type WrittenMessage } from "@/lib/api/assistApi";

const LANGS = [
  { id: "te-IN", label: "Telugu" },
  { id: "en-IN", label: "English" },
  { id: "hi-IN", label: "Hindi" },
];

function CopyButton({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      onClick={() => {
        navigator.clipboard?.writeText(text).then(() => {
          setDone(true);
          setTimeout(() => setDone(false), 1500);
        }).catch(() => {});
      }}
      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full border border-black/10 text-[11px] font-semibold text-black/70 hover:bg-black/[0.04] cursor-pointer"
    >
      {done ? <Check className="w-3 h-3" /> : <Copy className="w-3 h-3" />}
      {done ? "Copied" : "Copy"}
    </button>
  );
}

/** "Write it for me": type an idea, get a call opening, call points and a WhatsApp message. */
export default function MessageWriterCard() {
  const { activeOrg } = useAuth();
  const orgId = (activeOrg?.id || activeOrg?.organization_id) as string | undefined;
  const [idea, setIdea] = useState("");
  const [lang, setLang] = useState("te-IN");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<WrittenMessage | null>(null);

  const write = async () => {
    if (!orgId || idea.trim().length < 3) return;
    setBusy(true);
    setError(null);
    try {
      const res = await assistApi.writeMessage(orgId, idea.trim(), lang);
      setResult(res);
    } catch {
      setError("Could not write right now. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="bg-white rounded-[26px] border border-black/[0.06] p-5 sm:p-6 shadow-2xs space-y-4">
      <div className="flex items-start gap-3">
        <div className="w-9 h-9 rounded-full bg-[#D9C2FA]/50 flex items-center justify-center shrink-0">
          <PenLine className="w-4 h-4 text-[#5B21B6]" />
        </div>
        <div>
          <h2 className="text-base font-bold text-[#1A1A1A]">Write it for me</h2>
          <p className="text-xs text-black/60">
            Type your idea in your own words. We write the call opening, the points to say, and a WhatsApp message.
          </p>
        </div>
      </div>

      <textarea
        value={idea}
        onChange={(e) => setIdea(e.target.value)}
        rows={3}
        maxLength={1000}
        placeholder="Example: Remind my 10,000 clinic patients about the free dental check-up this Sunday"
        className="w-full border border-black/[0.08] focus:border-black/30 rounded-2xl p-3.5 text-sm text-[#1A1A1A] placeholder:text-black/40 focus:outline-none resize-none"
      />

      <div className="flex flex-wrap items-center gap-2">
        {LANGS.map((l) => (
          <button
            key={l.id}
            type="button"
            onClick={() => setLang(l.id)}
            className={`px-3 py-1.5 rounded-full text-xs font-semibold border cursor-pointer ${
              lang === l.id ? "bg-[#111111] text-white border-[#111111]" : "bg-white text-black/70 border-black/10 hover:bg-black/[0.04]"
            }`}
          >
            {l.label}
          </button>
        ))}
        <button
          type="button"
          onClick={write}
          disabled={busy || idea.trim().length < 3 || !orgId}
          className="ml-auto px-5 py-2 rounded-full bg-[#111111] hover:bg-black text-white text-xs font-semibold inline-flex items-center gap-2 disabled:opacity-40 cursor-pointer"
        >
          {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PenLine className="w-3.5 h-3.5" />}
          {busy ? "Writing..." : "Write"}
        </button>
      </div>

      {error && <p className="text-xs text-red-600">{error}</p>}

      {result && (
        <div className="grid gap-3 md:grid-cols-2">
          <div className="rounded-2xl border border-black/[0.06] p-4 space-y-2">
            <div className="flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-xs font-bold text-[#1A1A1A]">
                <Phone className="w-3.5 h-3.5" /> For calls
              </span>
              <CopyButton text={`${result.call_opening}\n\n${result.call_points.map((p) => `- ${p}`).join("\n")}`} />
            </div>
            <p className="text-sm text-[#1A1A1A] leading-relaxed">{result.call_opening}</p>
            <ul className="list-disc pl-5 text-xs text-black/70 space-y-1">
              {result.call_points.map((p, i) => (
                <li key={i}>{p}</li>
              ))}
            </ul>
          </div>
          <div className="rounded-2xl border border-black/[0.06] p-4 space-y-2">
            <div className="flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-xs font-bold text-[#1A1A1A]">
                <MessageCircle className="w-3.5 h-3.5" /> For WhatsApp
              </span>
              <CopyButton text={result.whatsapp_message} />
            </div>
            <p className="text-sm text-[#1A1A1A] leading-relaxed whitespace-pre-line">{result.whatsapp_message}</p>
            <p className="text-[11px] text-black/50">Always keeps a way for people to stop messages.</p>
          </div>
        </div>
      )}
    </div>
  );
}
