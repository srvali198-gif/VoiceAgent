"use client";

import React, { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { AlertTriangle, CheckCircle2, ChevronLeft, Clock, FileUp, Loader2, PhoneOutgoing, Plus, Users, X } from "lucide-react";
import { useAuth } from "@/context/AuthContext";
import {
  looksLikePhone,
  outboundApi,
  parsePeopleCsv,
  type OutboundList,
  type OutboundListDetail,
  type OutboundStatus,
} from "@/lib/api/outboundApi";

const card = "bg-white rounded-2xl border border-[#E9E1D4] shadow-xs";
const field = "w-full px-3 py-2 text-xs bg-[#FAF5E9]/50 border border-[#E9E1D4] rounded-lg text-[#283A50] focus:outline-none focus:bg-white focus:border-[#283A50]";
const btnDark = "inline-flex items-center gap-1.5 px-4 py-2 rounded-full bg-[#283A50] hover:bg-black text-white font-semibold text-xs cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed";
const btnLight = "inline-flex items-center gap-1.5 px-4 py-2 rounded-full bg-white border border-[#E9E1D4] hover:bg-[#FAF5E9] text-[#283A50] font-semibold text-xs cursor-pointer disabled:opacity-50";
const DAYS = ["", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

const when = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";

const statusTone: Record<string, string> = {
  Waiting: "bg-[#FAF5E9] text-[#707684] border-[#E9E1D4]",
  Calling: "bg-[#EAF2ED] text-[#3B6655] border-[#B8D5C5]",
  Done: "bg-[#283A50] text-white border-[#283A50]",
  "Not reached": "bg-[#FDF6EB] text-[#8C6228] border-[#ECCB9C]",
  Cancelled: "bg-rose-50 text-rose-700 border-rose-200",
};

function Pill({ text }: { text: string }) {
  return <span className={`text-[10px] px-2 py-0.5 rounded-full border font-semibold whitespace-nowrap ${statusTone[text] || statusTone.Waiting}`}>{text}</span>;
}

export default function OutboundCallsView() {
  const { activeOrg } = useAuth();
  const orgId = activeOrg?.organization_id || "";
  const [status, setStatus] = useState<OutboundStatus | null>(null);
  const [lists, setLists] = useState<OutboundList[]>([]);
  const [openId, setOpenId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [toast, setToast] = useState<{ text: string; error?: boolean } | null>(null);
  const [tick, setTick] = useState(0);
  const refresh = () => setTick((t) => t + 1);

  const showToast = (text: string, error = false) => {
    setToast({ text, error });
    setTimeout(() => setToast(null), 5000);
  };

  useEffect(() => {
    if (!orgId) return;
    let alive = true;
    Promise.all([outboundApi.status(orgId), outboundApi.lists(orgId)])
      .then(([s, l]) => { if (alive) { setStatus(s); setLists(l); } })
      .catch((e) => { if (alive) showToast(e instanceof Error ? e.message : "Could not load", true); });
    return () => { alive = false; };
  }, [orgId, tick]);

  // Refresh progress while calls are going on
  const anyActive = lists.some((l) => l.status === "active" && (l.progress.waiting > 0 || l.progress.calling > 0));
  useEffect(() => {
    if (!anyActive) return;
    const t = setInterval(() => setTick((n) => n + 1), 15000);
    return () => clearInterval(t);
  }, [anyActive]);

  return (
    <div className="space-y-6 font-sans text-[#283A50] pb-12">
      {toast && (
        <div role="status" className={`fixed bottom-6 right-6 z-50 text-white text-xs px-4 py-2.5 rounded-lg shadow-md flex items-center gap-2 max-w-sm ${toast.error ? "bg-rose-700" : "bg-[#283A50]"}`}>
          {toast.error ? <AlertTriangle className="w-4 h-4 shrink-0" /> : <CheckCircle2 className="w-4 h-4 shrink-0" />}
          <span>{toast.text}</span>
        </div>
      )}

      <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-4 pb-4 border-b border-[#E9E1D4]">
        <div>
          <div className="flex items-center gap-2">
            <Link href="/dashboard" className="text-xs font-semibold text-[#707684] hover:text-[#283A50]">Overview</Link>
            <span className="text-[#E9E1D4]">/</span>
            <span className="text-xs font-semibold bg-[#FAF5E9] border border-[#E9E1D4] px-3 py-0.5 rounded-full">Outbound calls</span>
          </div>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight mt-2">Outbound calls</h1>
          <p className="text-xs text-[#707684] mt-1">Upload a list of people. Your agent calls each person and greets them by name.</p>
        </div>
        {!creating && !openId && (
          <button type="button" className={btnDark} onClick={() => setCreating(true)} disabled={!orgId}>
            <Plus className="w-4 h-4" /> New list
          </button>
        )}
      </div>

      {status && (
        <div className={`${card} p-4 flex flex-wrap items-center gap-x-6 gap-y-2 text-xs`}>
          <span className="inline-flex items-center gap-1.5 font-semibold">
            <span className={`w-2 h-2 rounded-full ${status.calling_on ? "bg-[#3B6655]" : "bg-rose-600"}`} />
            {status.calling_on ? "Calling is ON" : "Calling is OFF (lists are saved and wait)"}
          </span>
          <span className="inline-flex items-center gap-1.5 text-[#707684]"><Clock className="w-3.5 h-3.5" />
            {status.calling_hours.start}–{status.calling_hours.end}, {status.calling_hours.days.map((d) => DAYS[d]).join(", ")}
          </span>
          <span className="text-[#707684]">{status.calls_at_once} calls at a time</span>
          <span className="text-[#707684]">Calls cost ₹5/min (Premium ₹7/min) from your credits</span>
        </div>
      )}

      {creating ? (
        <NewListForm orgId={orgId} status={status} onCancel={() => setCreating(false)}
          onDone={(msg) => { setCreating(false); showToast(msg); refresh(); }} onError={(m) => showToast(m, true)} />
      ) : openId ? (
        <ListDetail orgId={orgId} id={openId} onBack={() => { setOpenId(null); refresh(); }} onToast={showToast} />
      ) : (
        <div className={`${card} overflow-hidden`}>
          {lists.length === 0 ? (
            <div className="p-10 text-center text-xs text-[#707684] space-y-2">
              <PhoneOutgoing className="w-8 h-8 text-[#E9E1D4] mx-auto" />
              <p className="font-semibold text-[#283A50]">No lists yet</p>
              <p>Click “New list” and upload a CSV file with names and phone numbers.</p>
            </div>
          ) : (
            <div className="divide-y divide-[#E9E1D4]/60">
              {lists.map((l) => {
                const p = l.progress;
                const total = Math.max(1, l.scheduled);
                const pct = Math.round(((p.done + p.not_reached + p.cancelled) / total) * 100);
                return (
                  <button key={l.id} type="button" onClick={() => setOpenId(l.id)} className="w-full text-left p-4 hover:bg-[#FAF5E9]/40 cursor-pointer flex flex-col md:flex-row md:items-center gap-3 justify-between">
                    <div className="min-w-0 space-y-1">
                      <div className="flex items-center gap-2">
                        <strong className="text-sm truncate">{l.name}</strong>
                        {l.status === "cancelled" && <Pill text="Cancelled" />}
                      </div>
                      <p className="text-[11px] text-[#707684] line-clamp-1">{l.purpose}</p>
                      <div className="w-56 h-1.5 bg-[#FAF5E9] rounded-full overflow-hidden border border-[#E9E1D4]">
                        <div className="h-full bg-[#3B6655]" style={{ width: `${pct}%` }} />
                      </div>
                    </div>
                    <div className="flex items-center gap-4 text-xs">
                      {[["People", l.scheduled], ["Waiting", p.waiting], ["Calling", p.calling], ["Done", p.done], ["Not reached", p.not_reached]].map(([k, v]) => (
                        <div key={k as string} className="text-center">
                          <div className="font-bold">{v as number}</div>
                          <div className="text-[10px] text-[#707684]">{k as string}</div>
                        </div>
                      ))}
                      <span className="text-[10.5px] text-[#707684] hidden lg:inline">{when(l.created_at)}</span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function NewListForm({ orgId, status, onCancel, onDone, onError }: {
  orgId: string;
  status: OutboundStatus | null;
  onCancel: () => void;
  onDone: (msg: string) => void;
  onError: (msg: string) => void;
}) {
  const [name, setName] = useState("");
  const [purpose, setPurpose] = useState("");
  const [fileName, setFileName] = useState("");
  const [people, setPeople] = useState<Array<{ name: string; phone: string }>>([]);
  const [fileError, setFileError] = useState("");
  const [startMode, setStartMode] = useState<"now" | "later">("now");
  const [startAt, setStartAt] = useState("");
  const [tries, setTries] = useState(2);
  const [consent, setConsent] = useState(false);
  const [saving, setSaving] = useState(false);

  const good = useMemo(() => people.filter((p) => p.name.trim() && looksLikePhone(p.phone)), [people]);
  const bad = people.length - good.length;
  const max = status?.max_rows ?? 1000;

  const readFile = (f: File | undefined) => {
    if (!f) return;
    setFileName(f.name);
    const reader = new FileReader();
    reader.onload = () => {
      const { people: rows, error } = parsePeopleCsv(String(reader.result || ""));
      setFileError(error || "");
      setPeople(rows);
    };
    reader.readAsText(f);
  };

  const ready = name.trim().length >= 2 && purpose.trim().length >= 5 && good.length > 0 && good.length <= max && consent && (startMode === "now" || !!startAt);

  const submit = async () => {
    if (!ready) return;
    setSaving(true);
    try {
      const r = await outboundApi.create(orgId, {
        name: name.trim(), purpose: purpose.trim(), people, consent_confirmed: consent, tries_per_person: tries,
        start_at: startMode === "later" && startAt ? new Date(startAt).toISOString() : null,
      });
      onDone(r.message || "List saved.");
    } catch (e) {
      onError(e instanceof Error ? e.message : "Could not save the list");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className={`${card} p-5 space-y-5`}>
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-bold">New list</h2>
        <button type="button" onClick={onCancel} aria-label="Close" className="text-[#707684] hover:text-[#283A50] cursor-pointer"><X className="w-4 h-4" /></button>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <label className="space-y-1 block">
          <span className="text-[11px] font-semibold">List name</span>
          <input className={field} value={name} onChange={(e) => setName(e.target.value)} placeholder="B.Tech enquiries – November" maxLength={120} />
        </label>
        <label className="space-y-1 block">
          <span className="text-[11px] font-semibold">Tries per person</span>
          <select className={field} value={tries} onChange={(e) => setTries(Number(e.target.value))}>
            <option value={1}>1 try</option>
            <option value={2}>2 tries (call again if no answer)</option>
            <option value={3}>3 tries</option>
          </select>
        </label>
      </div>

      <label className="space-y-1 block">
        <span className="text-[11px] font-semibold">Why is Your agent calling?</span>
        <textarea className={`${field} resize-y`} rows={2} value={purpose} onChange={(e) => setPurpose(e.target.value)} maxLength={500}
          placeholder="They asked about B.Tech admissions. Tell them admissions are open and offer to explain fees and courses." />
        <span className="text-[10.5px] text-[#707684]">Your agent uses this to explain the call. It uses your knowledge base.</span>
      </label>

      <div className="space-y-2">
        <span className="text-[11px] font-semibold block">List of people (CSV file)</span>
        <label className="flex items-center gap-3 p-4 rounded-xl border border-dashed border-[#C8C1B4] bg-[#FAF5E9]/40 cursor-pointer hover:bg-[#FAF5E9]">
          <FileUp className="w-5 h-5 text-[#707684]" />
          <span className="text-xs">
            {fileName ? <strong>{fileName}</strong> : "Choose a CSV file"}
            <span className="block text-[10.5px] text-[#707684]">Two columns: <strong>name</strong> and <strong>phone</strong>. Example row: Ravi Kumar, 9876543210</span>
          </span>
          <input type="file" accept=".csv,text/csv" className="hidden" onChange={(e) => readFile(e.target.files?.[0])} />
        </label>
        {fileError && <p className="text-xs text-rose-700">{fileError}</p>}
        {people.length > 0 && (
          <div className="space-y-2">
            <p className="text-xs">
              <strong className="text-[#3B6655]">{good.length} people ready</strong>
              {bad > 0 && <span className="text-[#8C6228]"> · {bad} rows have a missing name or wrong number (they will be skipped)</span>}
              {good.length > max && <span className="text-rose-700"> · Too many: the limit is {max} per list</span>}
            </p>
            <div className="rounded-xl border border-[#E9E1D4] overflow-hidden">
              <table className="w-full text-xs">
                <thead className="bg-[#FAF5E9]/60 text-[10.5px] text-[#707684]"><tr><th className="text-left px-3 py-1.5">Name</th><th className="text-left px-3 py-1.5">Phone</th><th className="px-3 py-1.5" /></tr></thead>
                <tbody className="divide-y divide-[#E9E1D4]/60">
                  {people.slice(0, 5).map((p, i) => {
                    const ok = p.name.trim() && looksLikePhone(p.phone);
                    return (
                      <tr key={i}>
                        <td className="px-3 py-1.5">{p.name || <span className="text-rose-700">missing</span>}</td>
                        <td className="px-3 py-1.5 font-mono">{p.phone}</td>
                        <td className="px-3 py-1.5 text-right">{ok ? <CheckCircle2 className="w-3.5 h-3.5 text-[#3B6655] inline" /> : <AlertTriangle className="w-3.5 h-3.5 text-[#8C6228] inline" />}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              {people.length > 5 && <p className="px-3 py-1.5 text-[10.5px] text-[#707684] bg-[#FAF5E9]/40">…and {people.length - 5} more</p>}
            </div>
          </div>
        )}
      </div>

      <div className="space-y-2">
        <span className="text-[11px] font-semibold block">When to start</span>
        <div className="flex flex-wrap items-center gap-3 text-xs">
          <label className="inline-flex items-center gap-1.5 cursor-pointer"><input type="radio" className="accent-[#283A50]" checked={startMode === "now"} onChange={() => setStartMode("now")} /> Now (within calling hours)</label>
          <label className="inline-flex items-center gap-1.5 cursor-pointer"><input type="radio" className="accent-[#283A50]" checked={startMode === "later"} onChange={() => setStartMode("later")} /> Later</label>
          {startMode === "later" && <input type="datetime-local" className={`${field} w-auto`} value={startAt} onChange={(e) => setStartAt(e.target.value)} />}
        </div>
        {status && <p className="text-[10.5px] text-[#707684]">Calls happen only {status.calling_hours.start}–{status.calling_hours.end}, {status.calling_hours.days.map((d) => DAYS[d]).join(", ")}. Outside these hours they wait.</p>}
      </div>

      <label className="flex items-start gap-2 text-xs cursor-pointer p-3 rounded-xl bg-[#FDF6EB] border border-[#ECCB9C]">
        <input type="checkbox" className="mt-0.5 accent-[#283A50]" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
        <span><strong>Everyone on this list gave us their number and agreed to be called.</strong> Calling people who did not agree is not allowed.</span>
      </label>

      <div className="flex flex-wrap gap-2">
        <button type="button" className={btnDark} onClick={submit} disabled={!ready || saving}>
          {saving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <PhoneOutgoing className="w-3.5 h-3.5" />}
          {good.length ? `Start calls to ${good.length} people` : "Start calls"}
        </button>
        <button type="button" className={btnLight} onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

function ListDetail({ orgId, id, onBack, onToast }: { orgId: string; id: string; onBack: () => void; onToast: (m: string, e?: boolean) => void }) {
  const [d, setD] = useState<OutboundListDetail | null>(null);
  const [tick, setTick] = useState(0);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    outboundApi.detail(orgId, id).then((x) => { if (alive) setD(x); }).catch((e) => onToast(e instanceof Error ? e.message : "Could not load", true));
    return () => { alive = false; };
  }, [orgId, id, tick, onToast]);

  const active = !!d && d.status === "active" && (d.progress.waiting > 0 || d.progress.calling > 0);
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => setTick((n) => n + 1), 15000);
    return () => clearInterval(t);
  }, [active]);

  const stop = async () => {
    if (!window.confirm("Stop this list? People not called yet will not be called.")) return;
    setBusy(true);
    try {
      const r = await outboundApi.cancel(orgId, id);
      onToast(r.message || "List stopped.");
      setTick((n) => n + 1);
    } catch (e) {
      onToast(e instanceof Error ? e.message : "Could not stop", true);
    } finally {
      setBusy(false);
    }
  };

  if (!d) return <div className={`${card} p-10 flex items-center justify-center gap-2 text-xs text-[#707684]`}><Loader2 className="w-4 h-4 animate-spin" /> Loading…</div>;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button type="button" onClick={onBack} className={btnLight}><ChevronLeft className="w-3.5 h-3.5" /> All lists</button>
        {d.status === "active" && d.progress.waiting > 0 && (
          <button type="button" onClick={stop} disabled={busy} className={`${btnLight} text-rose-700`}>Stop this list</button>
        )}
      </div>
      <div className={`${card} p-5 space-y-2`}>
        <div className="flex items-center gap-2"><h2 className="text-base font-bold">{d.name}</h2>{d.status === "cancelled" && <Pill text="Cancelled" />}</div>
        <p className="text-xs text-[#707684]"><strong className="text-[#283A50]">Why Your agent calls:</strong> {d.purpose}</p>
        <div className="flex flex-wrap gap-4 text-xs pt-1">
          <span className="inline-flex items-center gap-1"><Users className="w-3.5 h-3.5" />{d.scheduled} people</span>
          <span>Waiting {d.progress.waiting}</span><span>Calling {d.progress.calling}</span><span>Done {d.progress.done}</span><span>Not reached {d.progress.not_reached}</span>
          {d.skipped > 0 && <span className="text-[#8C6228]">Skipped {d.skipped}</span>}
        </div>
      </div>

      <div className={`${card} overflow-hidden`}>
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="bg-[#FAF5E9]/60 text-[10.5px] uppercase tracking-wide text-[#707684]">
              <tr><th className="text-left px-4 py-2.5">Name</th><th className="text-left px-4 py-2.5">Phone</th><th className="text-left px-4 py-2.5">Status</th><th className="text-left px-4 py-2.5">Tries</th><th className="text-left px-4 py-2.5">Next try</th></tr>
            </thead>
            <tbody className="divide-y divide-[#E9E1D4]/60">
              {d.people.map((p, i) => (
                <tr key={i}>
                  <td className="px-4 py-2.5 font-semibold">{p.name}</td>
                  <td className="px-4 py-2.5 font-mono">{p.phone}</td>
                  <td className="px-4 py-2.5"><Pill text={p.status} /></td>
                  <td className="px-4 py-2.5">{p.tries}/{p.max_tries}</td>
                  <td className="px-4 py-2.5 text-[#707684]">{when(p.next_try_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {d.skipped_people.length > 0 && (
        <div className={`${card} p-4 space-y-2`}>
          <h3 className="text-sm font-bold">Skipped ({d.skipped_people.length})</h3>
          <ul className="text-xs divide-y divide-[#E9E1D4]/60">
            {d.skipped_people.map((s, i) => (
              <li key={i} className="py-1.5 flex justify-between gap-3">
                <span>Row {s.row}: {s.name || "(no name)"}{s.phone_last4 ? ` · …${s.phone_last4}` : ""}</span>
                <span className="text-[#8C6228]">{s.reason}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
