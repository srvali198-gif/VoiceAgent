"use client";

import * as React from "react";
import { BarChart3, Clock, Download, IndianRupee, PhoneIncoming, Search, Users } from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import { Badge, Button, Card, CardBody, CardHeader, DataTable, EmptyState, ErrorState, Input, Pagination, Select, Skeleton, Stat, Tabs, type BadgeTone, type Column } from "@/components/cw/ui";
import { formatWhen, maskNumber } from "@/components/cw/domain/badges";
import {useQuery} from "@tanstack/react-query";
import {callsApi} from "@/lib/api/callsApi";
import { useOrgId, useLeads, useUsage } from "@/lib/query/hooks";
import type { LeadResponse } from "@/types/backend";

type Range = "7" | "30" | "90";
const ist = (date:Date)=>new Date(date.getTime()+19800000);
const iso = (date:Date)=>ist(date).toISOString().slice(0,10);
const inr = (n?: number) => `₹${(n ?? 0).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;

const OUTCOME_LABEL: Record<string, string> = {
  interested: "Interested",
  callback_requested: "Wants a callback",
  needs_review: "Needs review",
  not_interested: "Not interested",
  opted_out: "Opted out",
  no_conversation: "Caller silent",
  dropped_early: "Dropped early",
  no_answer: "No answer",
  busy: "Busy",
  failed: "Failed",
};

const LEAD_TONE: Record<string, BadgeTone> = { hot: "danger", high: "danger", warm: "warning", medium: "warning", cold: "neutral", low: "neutral" };

export default function AnalyticsScreen() {
  const [range, setRange] = React.useState<Range>("30");
  const [{ to, days }] = React.useState(() => {
    const now = new Date();
    return { to: iso(now), days: now.getTime() };
  });
  const fromDate = React.useMemo(() => {
    const d = new Date(days);
    d.setUTCDate(d.getUTCDate() - (Number(range) - 1));
    return iso(d);
  }, [range, days]);

  const usage = useUsage(fromDate, to);
  const orgId=useOrgId();
  const calls=useQuery({
    queryKey:["analytics-calls",orgId,fromDate,to], enabled:!!orgId,
    queryFn:async ({signal})=>{
      const records=new Map<string,import("@/types/backend").CallResponse>();
      for(let page=1;;page++){
        signal.throwIfAborted();
        const {items=[],total=0}=await callsApi.listCalls(orgId!,{page,pageSize:100,direction:"all"});
        let recent=false;
        for(const call of items){
          const timestamp=Date.parse(call.started_at||call.start_time||"");
          if(!Number.isFinite(timestamp)) continue;
          const day=iso(new Date(timestamp));
          if(day>=fromDate && day<=to){recent=true;records.set(call.id,call)}
        }
        if(!items.length || page*100>=total || (!recent && items.every(c=>Date.parse(c.started_at||c.start_time||"")<Date.parse(fromDate+"T00:00:00+05:30")))) break;
      }
      return {items:Array.from(records.values())};
    }
  });
  const hours=Array<number>(24).fill(0);
  const languages=new Map<string,number>();
  const byAgent=new Map<string,{count:number,seconds:number,interested:number}>();
  const interested=new Set<string>();
  let transfers=0;
  for(const c of calls.data?.items??[]){
    hours[ist(new Date((c.started_at||c.start_time)!)).getUTCHours()]++;
    if(c.language_detected) languages.set(c.language_detected,(languages.get(c.language_detected)||0)+1);
    if(c.transferred_to_human) transfers++;
    const key=c.agent_name||c.agent_id||"Unassigned";
    const stats=byAgent.get(key)??{count:0,seconds:0,interested:0};
    stats.count++; stats.seconds+=c.duration_seconds||0;
    if(c.outcome?.label==="interested"){
      stats.interested++;
      const person=c.direction==="outbound"?c.receiver_number:c.caller_number;
      if(person) interested.add(person);
    }
    byAgent.set(key,stats);
  }
  const series = React.useMemo(() => {
    const n = Number(range);
    const buckets: { day: string; label: string; count: number }[] = [];
    for (let i = n - 1; i >= 0; i--) {
      const d = new Date(days);
      d.setUTCDate(d.getUTCDate() - i);
      buckets.push({ day: iso(d), label: d.toLocaleDateString("en-IN", { day: "numeric", month: "short",timeZone:"Asia/Kolkata" }), count: 0 });
    }
    const idx = new Map(buckets.map((b, i) => [b.day, i]));
    for (const c of calls.data?.items ?? []) {
      const t = c.started_at || c.start_time;
      if (!t) continue;
      const i = idx.get(iso(new Date(t)));
      if (i !== undefined) buckets[i].count++;
    }
    return buckets;
  }, [calls.data, range, days]);

  const outcomes = React.useMemo(() => {
    const m = new Map<string, number>();
    for (const c of calls.data?.items ?? []) {
      const l = c.outcome?.label;
      if (l) m.set(l, (m.get(l) ?? 0) + 1);
    }
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [calls.data]);

  const max = Math.max(1, ...series.map((s) => s.count));
  const totalOutcomes = outcomes.reduce((n, [, v]) => n + v, 0);

  return (
    <div>
      <PageHeader
        title="Analytics & Leads"
        helper="How many people called, how the calls ended, and the details callers agreed to share."
        actions={<Tabs value={range} onValueChange={(v) => setRange(v as Range)} tabs={[{ value: "7", label: "Last 7 days" }, { value: "30", label: "30 days" },{value:"90",label:"90 days"}]} />}
      />

      {usage.isError ? (
        <Card className="mb-6">
          <ErrorState title="Couldn't load usage" error={usage.error} onRetry={() => usage.refetch()} />
        </Card>
      ) : (
        <div className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-5">
          <Stat icon={PhoneIncoming} label="Calls" value={usage.data?.total_calls_count ?? 0} loading={usage.isLoading} helper={`In the last ${range} days.`} />
          <Stat icon={Clock} label="Minutes talked" value={Math.round(usage.data?.total_voice_minutes ?? 0)} loading={usage.isLoading} helper="Billed voice minutes." />
          <Stat icon={Users} label="Interested callers" value={calls.isError?"—":interested.size} loading={calls.isLoading} helper="Unique numbers in this period."/>
          <Stat icon={IndianRupee} label="Spent" value={inr(usage.data?.total_cost_inr)} loading={usage.isLoading} helper="Taken from your credits." />
          <Stat
            icon={Clock}
            label="Average call"
            loading={usage.isLoading}
            value={usage.data && usage.data.total_calls_count ? `${((usage.data.total_voice_minutes / usage.data.total_calls_count) * 60).toFixed(0)}s` : "—"}
            helper="Minutes ÷ calls."
          />
        </div>
      )}

      <div className="mb-6 grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader
            icon={BarChart3}
            title="Calls per day"
            helper="Calls by start date in India time."
          />
          <CardBody>
            {calls.isLoading ? (
              <Skeleton className="h-48 w-full" />
            ) : calls.isError ? (
              <ErrorState title="Couldn't load calls" error={calls.error} onRetry={() => calls.refetch()} />
            ) : series.every((s) => s.count === 0) ? (
              <EmptyState icon={BarChart3} title="No calls in this range" helper="Calls show up here by day once people start ringing your numbers." />
            ) : (
              <figure>
                <div className="flex h-48 items-end gap-[2px] border-b border-cw-border" role="img" aria-label="Calls per day bar chart; values in the table below">
                  {series.map((s) => (
                    <div key={s.day} className="group relative flex h-full flex-1 items-end">
                      <div
                        className="w-full rounded-t-[4px] bg-cw-brand transition-opacity group-hover:opacity-80"
                        style={{ height: `${(s.count / max) * 100}%`, minHeight: s.count ? 2 : 0 }}
                      />
                      <div className="pointer-events-none absolute bottom-full left-1/2 z-10 mb-1 hidden -translate-x-1/2 whitespace-nowrap rounded-cw-sm bg-cw-text px-2 py-1 text-[11px] text-cw-bg group-hover:block">
                        {s.label}: {s.count} call{s.count === 1 ? "" : "s"}
                      </div>
                    </div>
                  ))}
                </div>
                <div className="mt-1 flex justify-between text-[11px] text-cw-subtle">
                  <span>{series[0]?.label}</span>
                  <span>{series[series.length - 1]?.label}</span>
                </div>
                <table className="sr-only">
                  <caption>Calls per day</caption>
                  <tbody>
                    {series.map((s) => (
                      <tr key={s.day}>
                        <th scope="row">{s.label}</th>
                        <td>{s.count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </figure>
            )}
          </CardBody>
        </Card>

        <Card>
          <CardHeader icon={PhoneIncoming} title="How calls ended" helper="From the latest calls, worked out from each transcript." />
          <CardBody>
            {calls.isLoading ? (
              <Skeleton className="h-40 w-full" />
            ) : outcomes.length === 0 ? (
              <EmptyState icon={PhoneIncoming} title="No outcomes yet" helper="Each finished call gets an outcome like Interested or Needs review." className="py-4" />
            ) : (
              <ul className="space-y-2.5">
                {outcomes.map(([label, n]) => (
                  <li key={label}>
                    <div className="mb-1 flex justify-between text-xs">
                      <span className="text-cw-text">{OUTCOME_LABEL[label] ?? label}</span>
                      <span className="tabular-nums text-cw-muted">
                        {n} · {Math.round((n / totalOutcomes) * 100)}%
                      </span>
                    </div>
                    <div className="h-2 rounded-full bg-cw-surface-2">
                      <div className="h-2 rounded-full bg-cw-brand" style={{ width: `${(n / totalOutcomes) * 100}%` }} />
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </CardBody>
        </Card>
      </div>

      {calls.data && <>
        <div className="grid gap-4 lg:grid-cols-3 mb-5">
         <Card className="lg:col-span-2"><CardHeader title="Busiest hours" helper="Calls by hour in India time"/>
         <CardBody><div className="h-40 flex items-end gap-1">{hours.map((count,h)=><div key={h} title={h+":00 · "+count+" calls"} className="flex-1 rounded-t bg-slate-800" style={{height:100*count/Math.max(1,...hours)+"%"}}/>)}</div>
         <div className="flex justify-between text-xs mt-2">{["12 AM","6 AM","Noon","6 PM","11 PM"].map(t=><span key={t}>{t}</span>)}</div></CardBody></Card>
         <Card><CardHeader title="Languages"/><CardBody>{!languages.size && <p>No language data</p>}
         {Array.from(languages,([lang,n])=><p key={lang}>{lang} · {n}</p>)}<p className="border-t mt-4 pt-4">Passed to your team · {transfers}</p></CardBody></Card>
        </div>
        <Card className="mb-6"><CardHeader title="By agent"/><CardBody><div className="overflow-auto"><table className="w-full text-left text-sm"><thead><tr><th>Agent</th><th>Calls</th><th>Interested calls</th><th>Minutes</th></tr></thead>
        <tbody>{Array.from(byAgent,([name,a])=><tr key={name} className="border-t"><td className="py-3">{name}</td><td>{a.count}</td><td>{a.interested}</td><td>{(a.seconds/60).toFixed(1)}</td></tr>)}</tbody></table></div></CardBody></Card>
      </>}
      <LeadsTable />
    </div>
  );
}

const PAGE_SIZE = 20;

function LeadsTable() {
  const [page, setPage] = React.useState(1);
  const [status, setStatus] = React.useState("all");
  const [search, setSearch] = React.useState("");
  const [query, setQuery] = React.useState("");
  React.useEffect(() => {
    const t = setTimeout(() => (setQuery(search.trim()), setPage(1)), 300);
    return () => clearTimeout(t);
  }, [search]);
  const leads = useLeads({ page, pageSize: PAGE_SIZE, status, search: query || undefined });
  const [exporting, setExporting] = React.useState(false);

  const columns: Column<LeadResponse>[] = [
    { key: "name", header: "Name", cell: (l) => l.full_name || <span className="text-cw-subtle">Not given</span> },
    { key: "phone", header: "Phone", cell: (l) => <span className="tabular-nums">{maskNumber(l.phone_number)}</span> },
    { key: "want", header: "Asked about", cell: (l) => l.interested_course || <span className="text-cw-subtle">—</span> },
    { key: "int", header: "Interest", cell: (l) => <Badge tone={LEAD_TONE[l.interest_level] ?? "neutral"}>{l.interest_level}</Badge> },
    { key: "st", header: "Status", cell: (l) => <span className="capitalize">{l.status}</span> },
    { key: "when", header: "Added", cell: (l) => <span className="text-cw-muted">{formatWhen(l.created_at)}</span> },
  ];

  // CSV of the current filter: the full phone number is included because the owner is exporting their own leads.
  const exportCsv = async () => {
    setExporting(true);
    try {
      const rows = leads.data?.items ?? [];
      const head = ["Name", "Phone", "Email", "Asked about", "Interest", "Status", "Added"];
      const esc = (v: unknown) => `"${String(v ?? "").replace(/^(?=\s*[=+@-])/, "'").replace(/"/g, '""')}"`;
      const csv = [head, ...rows.map((l) => [l.full_name, l.phone_number, l.email, l.interested_course, l.interest_level, l.status, l.created_at])]
        .map((r) => r.map(esc).join(","))
        .join("\n");
      const url = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = `callwise-leads-page${page}.csv`;
      a.click();
      URL.revokeObjectURL(url);
    } finally {
      setExporting(false);
    }
  };

  return (
    <Card>
      <CardHeader
        icon={Users}
        title="Leads"
        helper="People who agreed on a call to share their details for a follow-up."
        action={
          <Button variant="secondary" size="sm" onClick={exportCsv} loading={exporting} disabled={!leads.data?.items?.length}>
            <Download aria-hidden /> Download page CSV
          </Button>
        }
      />
      <div className="flex flex-wrap gap-2 px-4 pb-3">
        <div className="relative w-full max-w-xs">
          <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-cw-subtle" aria-hidden />
          <Input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search name or number" aria-label="Search leads" className="pl-9" />
        </div>
        <div className="w-40">
          <Select
            value={status}
            onValueChange={(v) => (setStatus(v), setPage(1))}
            ariaLabel="Lead status"
            options={[
              { value: "all", label: "Any status" },
              { value: "new", label: "New" },
              { value: "contacted", label: "Contacted" },
              { value: "qualified", label: "Qualified" },
              { value: "enrolled", label: "Enrolled" },
              { value: "lost", label: "Lost" },
            ]}
          />
        </div>
      </div>
      {leads.isError ? (
        <ErrorState title="Couldn't load leads" error={leads.error} onRetry={() => leads.refetch()} />
      ) : (
        <>
          <DataTable
            columns={columns}
            rows={leads.data?.items}
            rowKey={(l) => l.id}
            loading={leads.isLoading}
            empty={
              <EmptyState
                icon={Users}
                title={query || status !== "all" ? "No leads match" : "No leads yet"}
                helper={
                  query || status !== "all"
                    ? "Try another search or status."
                    : "When a caller says yes to a follow-up, the agent saves their name and what they asked about here."
                }
              />
            }
          />
          <Pagination page={page} pageSize={PAGE_SIZE} total={leads.data?.total ?? 0} onPageChange={setPage} />
        </>
      )}
    </Card>
  );
}
