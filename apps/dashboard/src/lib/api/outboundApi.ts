import { apiClient } from "./client";

interface Envelope<T> {
  success: boolean;
  data: T;
  message?: string;
}

export interface OutboundStatus {
  calling_on: boolean;
  calling_hours: { start: string; end: string; days: number[]; timezone: string };
  calls_at_once: number;
  max_rows: number;
  tries_per_person: number;
}

export interface OutboundProgress {
  waiting: number;
  calling: number;
  done: number;
  not_reached: number;
  cancelled: number;
}

export interface OutboundList {
  id: string;
  name: string;
  purpose: string;
  status: "active" | "cancelled";
  total_rows: number;
  scheduled: number;
  skipped: number;
  start_at: string | null;
  created_at: string | null;
  progress: OutboundProgress;
}

export interface OutboundPerson {
  name: string | null;
  phone: string;
  status: string;
  tries: number;
  max_tries: number;
  next_try_at: string | null;
  last_result: string | null;
  row: number | null;
}

export interface SkippedPerson {
  row: number;
  name: string;
  phone_last4: string;
  reason: string;
}

export interface OutboundListDetail extends OutboundList {
  people: OutboundPerson[];
  skipped_people: SkippedPerson[];
}

export interface NewOutboundList {
  name: string;
  purpose: string;
  people: Array<{ name: string; phone: string }>;
  consent_confirmed: boolean;
  start_at?: string | null;
  tries_per_person: number;
}

const base = (orgId: string) => `/organizations/${orgId}/outbound`;
const opts = (orgId: string) => ({ organizationId: orgId, timeoutMs: 60000 });

export const outboundApi = {
  status: async (orgId: string) => (await apiClient.get<Envelope<OutboundStatus>>(`${base(orgId)}/status`, opts(orgId))).data,
  lists: async (orgId: string) => (await apiClient.get<Envelope<OutboundList[]>>(`${base(orgId)}/lists`, opts(orgId))).data,
  detail: async (orgId: string, id: string) => (await apiClient.get<Envelope<OutboundListDetail>>(`${base(orgId)}/lists/${id}`, opts(orgId))).data,
  create: async (orgId: string, body: NewOutboundList) =>
    await apiClient.post<Envelope<OutboundList>>(`${base(orgId)}/lists`, body, opts(orgId)),
  cancel: async (orgId: string, id: string) =>
    await apiClient.post<Envelope<OutboundList>>(`${base(orgId)}/lists/${id}/cancel`, {}, opts(orgId)),
};

/** Reads a CSV with a name column and a phone column (header names are flexible). */
export function parsePeopleCsv(text: string): { people: Array<{ name: string; phone: string }>; error?: string } {
  const lines = text.replace(/^﻿/, "").split(/\r?\n/).filter((l) => l.trim());
  if (lines.length === 0) return { people: [], error: "The file is empty." };
  const split = (line: string): string[] => {
    const out: string[] = [];
    let cur = "";
    let quoted = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (ch === '"') {
        if (quoted && line[i + 1] === '"') { cur += '"'; i++; } else quoted = !quoted;
      } else if ((ch === "," || ch === ";" || ch === "\t") && !quoted) {
        out.push(cur.trim());
        cur = "";
      } else cur += ch;
    }
    out.push(cur.trim());
    return out;
  };
  const head = split(lines[0]).map((h) => h.toLowerCase());
  let nameIdx = head.findIndex((h) => /name|student|parent/.test(h));
  let phoneIdx = head.findIndex((h) => /phone|mobile|number|contact|whatsapp/.test(h));
  let rows = lines.slice(1);
  if (nameIdx < 0 || phoneIdx < 0) {
    // No header: guess which column holds digits
    const first = split(lines[0]);
    phoneIdx = first.findIndex((c) => (c.replace(/\D/g, "").length >= 10));
    if (phoneIdx < 0) return { people: [], error: "Could not find a phone number column." };
    nameIdx = phoneIdx === 0 ? 1 : 0;
    rows = lines;
  }
  const people = rows.map((l) => {
    const cells = split(l);
    return { name: cells[nameIdx] || "", phone: cells[phoneIdx] || "" };
  }).filter((p) => p.name || p.phone);
  return { people };
}

/** Same rule as the server: Indian mobiles in any format, or +country numbers. */
export function looksLikePhone(raw: string): boolean {
  const d = raw.replace(/\D/g, "");
  if (raw.trim().startsWith("+")) return d.length >= 10 && d.length <= 15;
  const local = d.length === 11 && d.startsWith("0") ? d.slice(1) : d.length === 12 && d.startsWith("91") ? d.slice(2) : d;
  return local.length === 10 && /[6-9]/.test(local[0]);
}
