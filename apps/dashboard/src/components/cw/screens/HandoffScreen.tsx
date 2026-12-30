"use client";

import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, CheckCircle2, History, PhoneForwarded, Plus, ShieldCheck, Trash2, User, Users } from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import { Badge, Button, Card, CardBody, CardHeader, DataTable, EmptyState, ErrorState, Field, Input, Skeleton, Slider, Tabs, toast, type BadgeTone, type Column } from "@/components/cw/ui";
import { formatDuration, formatWhen, maskNumber } from "@/components/cw/domain/badges";
import { handoffApi, type CounselorMemberPayload, type HandoffConfigData, type HandoffHistoryItemData, type ValidationIssue } from "@/lib/api/handoffApi";
import { qk, useHandoff, useOrgId } from "@/lib/query/hooks";

type Method = "direct_counselor" | "counselor_group";

const PUB: Record<HandoffConfigData["publication_status"], { tone: BadgeTone; label: string }> = {
  draft: { tone: "warning", label: "Draft" },
  validated: { tone: "info", label: "Checked" },
  published: { tone: "success", label: "Live" },
  awaiting_provisioning: { tone: "warning", label: "Waiting for setup" },
};

const HISTORY_TONE: Record<string, BadgeTone> = { completed: "success", connected: "success", answered: "success", failed: "danger", no_answer: "warning", busy: "warning" };

/**
 * Counselor Handoff. Data: handoff/config (useHandoff), PUT handoff/direct | handoff/group (save draft),
 * POST handoff/validate, handoff/activate, handoff/disable, GET handoff/history. Same calls and payloads
 * as the earlier settings page (fallback_action stays "ai_announcement").
 */
export default function HandoffScreen() {
  const [tab, setTab] = React.useState("setup");
  return (
    <div>
      <PageHeader
        title="Counselor Handoff"
        helper="When a caller asks for a person, the agent passes the call to your counselor's phone."
        actions={<Tabs value={tab} onValueChange={setTab} tabs={[{ value: "setup", label: "Setup" }, { value: "history", label: "Past handoffs" }]} />}
      />
      {tab === "setup" ? <Setup /> : <HistoryList />}
    </div>
  );
}

function Setup() {
  const orgId = useOrgId();
  const qc = useQueryClient();
  const cfg = useHandoff();
  const [method, setMethod] = React.useState<Method>("direct_counselor");
  const [direct, setDirect] = React.useState({ name: "", phone: "", department: "Admissions" });
  const [group, setGroup] = React.useState({ name: "Admissions Counselor Group", department: "Admissions" });
  const [members, setMembers] = React.useState<CounselorMemberPayload[]>([]);
  const [newMember, setNewMember] = React.useState({ name: "", phone: "" });
  const [ring, setRing] = React.useState(25);
  const [fallback, setFallback] = React.useState("");
  const [issues, setIssues] = React.useState<ValidationIssue[]>([]);
  const [loadedFor, setLoadedFor] = React.useState<string | null>(null);

  // Fill the form once per loaded config version (same mapping as the earlier page).
  const d = cfg.data;
  const stamp = d ? `${d.organization_id}:${d.config_version}` : null;
  if (d && loadedFor !== stamp) {
    setLoadedFor(stamp);
    setMethod(d.active_method || "direct_counselor");
    if (d.direct_counselor) setDirect({ name: d.direct_counselor.name || "", phone: d.direct_counselor.phone_number || "", department: d.direct_counselor.department || "Admissions" });
    if (d.counselor_group) {
      setGroup({ name: d.counselor_group.name || "Admissions Counselor Group", department: d.counselor_group.department || "Admissions" });
      setMembers(
        (d.counselor_group.members ?? []).map((m) => ({ counselor_id: m.counselor_id, name: m.name, phone_number: m.phone_number, department: m.department || "Admissions", priority_order: m.priority_order, active: m.active })),
      );
    }
    setRing(d.ring_timeout_seconds || 25);
    setFallback(d.fallback_message || "");
  }

  const setData = (next: HandoffConfigData) => qc.setQueryData(qk.handoff(orgId), next);
  const err = (e: Error) => toast.error(e.message || "Something went wrong");

  const save = useMutation({
    mutationFn: () =>
      method === "direct_counselor"
        ? handoffApi.saveDirectCounselor(orgId!, { name: direct.name.trim(), phone_number: direct.phone.trim(), department: direct.department, ring_timeout_seconds: ring, fallback_action: "ai_announcement", fallback_message: fallback })
        : handoffApi.saveCounselorGroup(orgId!, { name: group.name.trim(), department: group.department, ring_timeout_seconds: ring, fallback_action: "ai_announcement", fallback_message: fallback, members: members.map((m, i) => ({ ...m, priority_order: i + 1 })) }),
    onSuccess: (next) => (setData(next), setIssues([]), toast.success("Saved as a draft. Check it, then turn it on.")),
    onError: err,
  });
  const validate = useMutation({
    mutationFn: () => handoffApi.validateConfig(orgId!, method),
    onSuccess: (r) => {
      setIssues(r.issues);
      if (r.is_valid) {
        toast.success("All good. You can turn it on.");
        if (d) setData({ ...d, publication_status: "validated" });
      } else toast.error("A few things need fixing, listed below.");
    },
    onError: err,
  });
  const activate = useMutation({
    mutationFn: () => handoffApi.activateConfig(orgId!, method),
    onSuccess: (next) => (setData(next), setIssues([]), toast.success("Handoff is on for live calls.")),
    onError: err,
  });
  const disable = useMutation({
    mutationFn: () => handoffApi.disableConfig(orgId!),
    onSuccess: (next) => (setData(next), toast.info("Handoff is off. Callers asking for a person get a callback offer instead.")),
    onError: err,
  });

  const onSave = () => {
    if (method === "direct_counselor") {
      if (!direct.name.trim()) return toast.error("Enter the counselor's name.");
      if (!direct.phone.trim()) return toast.error("Enter the counselor's phone number.");
    } else {
      if (!group.name.trim()) return toast.error("Enter a group name.");
      if (!members.length) return toast.error("Add at least one counselor to the group.");
    }
    save.mutate();
  };
  const move = (i: number, by: number) => {
    const j = i + by;
    if (j < 0 || j >= members.length) return;
    const next = [...members];
    [next[i], next[j]] = [next[j], next[i]];
    setMembers(next.map((m, k) => ({ ...m, priority_order: k + 1 })));
  };

  if (cfg.isLoading) return <Skeleton className="h-96 w-full" />;
  if (cfg.isError) return <Card><ErrorState title="Couldn't load handoff settings" error={cfg.error} onRetry={() => cfg.refetch()} /></Card>;

  const pub = d ? PUB[d.publication_status] : undefined;
  const isLive = !!d?.enabled && d.publication_status === "published";

  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <div className="space-y-4 lg:col-span-2">
        <Card>
          <CardHeader icon={PhoneForwarded} title="Who gets the call" helper="Pick one person, or a group in order." />
          <CardBody>
            <div className="mb-5 grid gap-3 sm:grid-cols-2" role="radiogroup" aria-label="Handoff method">
              {([
                { v: "direct_counselor", icon: User, t: "One counselor", h: "Every handoff rings the same phone." },
                { v: "counselor_group", icon: Users, t: "A counselor group", h: "The first active person in your order gets the call." },
              ] as const).map((o) => (
                <button
                  key={o.v}
                  role="radio"
                  aria-checked={method === o.v}
                  onClick={() => setMethod(o.v)}
                  className={`flex items-start gap-3 rounded-cw-lg border p-4 text-left ${method === o.v ? "border-cw-brand bg-cw-brand-soft" : "border-cw-border hover:bg-cw-surface-2"}`}
                >
                  <o.icon className="mt-0.5 h-4 w-4 text-cw-brand" aria-hidden />
                  <span>
                    <span className="block text-sm font-medium">{o.t}</span>
                    <span className="block text-xs text-cw-muted">{o.h}</span>
                  </span>
                </button>
              ))}
            </div>

            {method === "direct_counselor" ? (
              <div className="grid gap-4 sm:grid-cols-2">
                <Field label="Counselor's name" htmlFor="h-name">
                  <Input id="h-name" value={direct.name} onChange={(e) => setDirect({ ...direct, name: e.target.value })} placeholder="e.g. Priya" />
                </Field>
                <Field label="Their phone" htmlFor="h-phone" helper="A mobile or landline with country code, e.g. +91 98xxxxxx.">
                  <Input id="h-phone" value={direct.phone} onChange={(e) => setDirect({ ...direct, phone: e.target.value })} placeholder="+91" />
                </Field>
                <Field label="Team" htmlFor="h-dept">
                  <Input id="h-dept" value={direct.department} onChange={(e) => setDirect({ ...direct, department: e.target.value })} />
                </Field>
              </div>
            ) : (
              <div className="space-y-4">
                <div className="grid gap-4 sm:grid-cols-2">
                  <Field label="Group name" htmlFor="g-name">
                    <Input id="g-name" value={group.name} onChange={(e) => setGroup({ ...group, name: e.target.value })} />
                  </Field>
                  <Field label="Team" htmlFor="g-dept">
                    <Input id="g-dept" value={group.department} onChange={(e) => setGroup({ ...group, department: e.target.value })} />
                  </Field>
                </div>
                <div>
                  <p className="mb-1 text-sm font-medium">Counselors, in order</p>
                  <p className="mb-2 text-xs text-cw-muted">The first active counselor gets the call. Ringing the next one when nobody answers is coming soon.</p>
                  {members.length === 0 ? (
                    <p className="rounded-cw-md border border-dashed border-cw-border p-3 text-sm text-cw-subtle">No one in the group yet. Add a counselor below.</p>
                  ) : (
                    <ol className="space-y-1.5">
                      {members.map((m, i) => (
                        <li key={`${m.phone_number}-${i}`} className="flex items-center gap-2 rounded-cw-md border border-cw-border px-3 py-2 text-sm">
                          <span className="w-5 tabular-nums text-cw-subtle">{i + 1}</span>
                          <span className="font-medium">{m.name}</span>
                          <span className="tabular-nums text-cw-muted">{maskNumber(m.phone_number)}</span>
                          {!m.active ? <Badge>Off</Badge> : null}
                          <span className="ml-auto flex">
                            <Button variant="ghost" size="icon" aria-label={`Move ${m.name} up`} onClick={() => move(i, -1)} disabled={i === 0}><ArrowUp aria-hidden /></Button>
                            <Button variant="ghost" size="icon" aria-label={`Move ${m.name} down`} onClick={() => move(i, 1)} disabled={i === members.length - 1}><ArrowDown aria-hidden /></Button>
                            <Button variant="ghost" size="icon" aria-label={`Remove ${m.name}`} onClick={() => setMembers(members.filter((_, k) => k !== i).map((x, k) => ({ ...x, priority_order: k + 1 })))}><Trash2 aria-hidden /></Button>
                          </span>
                        </li>
                      ))}
                    </ol>
                  )}
                  <div className="mt-2 flex flex-wrap gap-2">
                    <Input aria-label="New counselor name" className="max-w-[180px]" placeholder="Name" value={newMember.name} onChange={(e) => setNewMember({ ...newMember, name: e.target.value })} />
                    <Input aria-label="New counselor phone" className="max-w-[200px]" placeholder="+91 phone" value={newMember.phone} onChange={(e) => setNewMember({ ...newMember, phone: e.target.value })} />
                    <Button
                      variant="secondary"
                      onClick={() => {
                        if (!newMember.name.trim() || !newMember.phone.trim()) return toast.error("Enter a name and phone number.");
                        setMembers([...members, { name: newMember.name.trim(), phone_number: newMember.phone.trim(), department: group.department || "Admissions", priority_order: members.length + 1, active: true }]);
                        setNewMember({ name: "", phone: "" });
                      }}
                    >
                      <Plus aria-hidden /> Add
                    </Button>
                  </div>
                </div>
              </div>
            )}

            <div className="mt-5 grid gap-4 sm:grid-cols-2">
              <Field label={`Ring for ${ring} seconds`} htmlFor="h-ring" helper="How long their phone rings before the agent takes the call back.">
                <Slider value={ring} onValueChange={setRing} min={10} max={60} step={5} ariaLabel="Ring time in seconds" />
              </Field>
              <Field label="If nobody picks up, the agent says" htmlFor="h-fallback" helper="Leave empty for the standard callback offer.">
                <Input id="h-fallback" value={fallback} onChange={(e) => setFallback(e.target.value)} placeholder="Our counselor is busy. We'll call you back soon." />
              </Field>
            </div>

            {issues.length ? (
              <ul className="mt-4 space-y-1 rounded-cw-md border border-cw-border bg-cw-surface-2 p-3 text-sm" role="alert">
                {issues.map((x, i) => (
                  <li key={i} className={x.severity === "error" ? "text-cw-danger" : "text-cw-warning"}>
                    {x.message}
                  </li>
                ))}
              </ul>
            ) : null}
          </CardBody>
        </Card>
      </div>

      <div className="space-y-4">
        <Card>
          <CardHeader icon={ShieldCheck} title="Status" helper="Save, check, then turn on." badge={pub ? <Badge tone={pub.tone} dot={isLive}>{pub.label}</Badge> : undefined} />
          <CardBody className="space-y-2">
            <p className="text-sm text-cw-muted">
              {isLive
                ? `On for live calls using ${d?.active_method === "counselor_group" ? "the counselor group" : "one counselor"}.`
                : "Off. Callers who ask for a person are offered a callback instead."}
            </p>
            <Button variant="secondary" className="w-full" onClick={onSave} loading={save.isPending}>1. Save draft</Button>
            <Button variant="secondary" className="w-full" onClick={() => validate.mutate()} loading={validate.isPending}>
              <CheckCircle2 aria-hidden /> 2. Check it
            </Button>
            <Button className="w-full" onClick={() => activate.mutate()} loading={activate.isPending} disabled={d?.publication_status !== "validated"}>
              3. Turn on for live calls
            </Button>
            {d?.enabled ? (
              <Button variant="danger" className="w-full" onClick={() => disable.mutate()} loading={disable.isPending}>
                Turn off
              </Button>
            ) : null}
          </CardBody>
        </Card>
      </div>
    </div>
  );
}

function HistoryList() {
  const orgId = useOrgId();
  const h = useQuery({ queryKey: ["handoff-history", orgId], queryFn: () => handoffApi.getHistory(orgId!, 50, 0), enabled: !!orgId });
  const columns: Column<HandoffHistoryItemData>[] = [
    { key: "w", header: "When", cell: (x) => <span className="text-cw-muted">{formatWhen(x.created_at)}</span> },
    { key: "to", header: "Passed to", cell: (x) => x.answered_counselor_name || x.counselor_name || x.group_name || "—" },
    { key: "n", header: "Phone", cell: (x) => <span className="tabular-nums">{maskNumber(x.destination_phone_number)}</span> },
    { key: "s", header: "Result", cell: (x) => <Badge tone={HISTORY_TONE[x.status] ?? "neutral"} className="capitalize">{x.status.replace(/_/g, " ")}</Badge> },
    { key: "d", header: "Length", cell: (x) => formatDuration(x.duration_seconds) },
    { key: "r", header: "Note", cell: (x) => <span className="text-xs text-cw-muted">{x.failure_reason ?? ""}</span> },
  ];
  return (
    <Card>
      <CardHeader icon={History} title="Past handoffs" helper="The last 50 calls the agent passed to a person." />
      {h.isError ? (
        <ErrorState title="Couldn't load handoffs" error={h.error} onRetry={() => h.refetch()} />
      ) : (
        <DataTable
          columns={columns}
          rows={h.data}
          rowKey={(x) => x.id}
          loading={h.isLoading}
          empty={<EmptyState icon={History} title="No handoffs yet" helper="When a caller asks for a person and the agent passes the call on, it shows up here." />}
        />
      )}
    </Card>
  );
}
