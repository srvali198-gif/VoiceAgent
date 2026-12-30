"use client";

import * as React from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { Bot, Hash, Pencil, Phone, PhoneCall, Plus, Route } from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import { Badge, Button, Card, CardHeader, DataTable, Dialog, EmptyState, ErrorState, Field, Input, Select, Skeleton, toast, type Column } from "@/components/cw/ui";
import { PlanBadge } from "@/components/cw/domain/badges";
import { didDirectoryApi, type DIDOrgOption, type DIDRow, type DIDUpsert, type VoicePlan } from "@/lib/api/didDirectoryApi";
import { qk, useDIDDirectory, useOrgId } from "@/lib/query/hooks";

const SOURCE_TEXT: Record<DIDRow["plan_source"], string> = {
  agent: "Set on the agent",
  organization: "From the workspace plan",
  default: "Default (no plan set)",
};

/**
 * Phone Numbers. Data: GET /did-directory (numbers across this login's workspaces + the numbers Callwise
 * provides that are still free), POST /did-directory/claim to take one for an agent, PUT /did-directory to
 * change an existing number's agent / plan / documents. Typing a new number is for platform admins only.
 */
export default function NumbersScreen() {
  const orgId = useOrgId();
  const qc = useQueryClient();
  const dir = useDIDDirectory();
  const [form, setForm] = React.useState<DIDUpsert | null>(null);
  const [formError, setFormError] = React.useState<string | null>(null);
  const [getOpen, setGetOpen] = React.useState(false);

  const rows = dir.data?.numbers ?? [];
  const mine = rows.filter((r) => r.organization_id === orgId);
  const orgs = dir.data?.organizations ?? [];
  const editableOrgs = orgs.filter((o) => o.role === "owner" || o.role === "admin");
  const canAdd = !!dir.data?.can_add_any_number && editableOrgs.length > 0;
  const currentOrg = orgs.find((o) => o.id === orgId);
  const canTake = !!currentOrg && (currentOrg.role === "owner" || currentOrg.role === "admin");
  const formOrg = orgs.find((o) => o.id === form?.organization_id);

  const save = useMutation({
    mutationFn: (body: DIDUpsert) => didDirectoryApi.save(body),
    onSuccess: (next, body) => {
      qc.setQueryData(qk.didDirectory(), next);
      toast.success(`${body.number} saved. New calls use it right away.`);
      setForm(null);
    },
    onError: (e: Error) => setFormError(e.message || "Could not save this number."),
  });

  const openAdd = () => {
    const org = editableOrgs.find((o) => o.id === orgId) ?? editableOrgs[0];
    setFormError(null);
    setForm({
      phone_id: null,
      number: "",
      organization_id: org?.id || "",
      plan: org?.plan || "standard",
      agent_id: org?.agents.find((a) => a.is_active)?.id || "",
      knowledge_document_ids: [],
    });
  };
  const openEdit = (r: DIDRow) => {
    setFormError(null);
    setForm({ phone_id: r.phone_id, number: r.number, organization_id: r.organization_id, plan: r.plan, agent_id: r.agent_id || "", knowledge_document_ids: r.knowledge_document_ids });
  };
  const onOrgChange = (id: string) => {
    const org = orgs.find((o) => o.id === id);
    setForm((f) => f && { ...f, organization_id: id, plan: org?.plan || "standard", agent_id: org?.agents.find((a) => a.is_active)?.id || "", knowledge_document_ids: [] });
  };
  const submit = () => {
    if (!form) return;
    if (!form.number.trim()) return setFormError("Enter the phone number.");
    if (!form.organization_id) return setFormError("Choose a workspace.");
    if (!form.agent_id) return setFormError("Choose the agent that answers this number.");
    setFormError(null);
    save.mutate({ ...form, number: form.number.trim() });
  };

  const columns: Column<DIDRow>[] = [
    { key: "n", header: "Number", cell: (r) => <span className="font-medium tabular-nums">{r.number}</span> },
    { key: "o", header: "Workspace", cell: (r) => r.organization_name },
    { key: "a", header: "Answered by", cell: (r) => r.agent_name ?? <span className="text-cw-danger">No agent</span> },
    {
      key: "p",
      header: "Plan",
      cell: (r) => (
        <div>
          <PlanBadge plan={r.plan} />
          <p className="mt-0.5 text-[11px] text-cw-subtle">{SOURCE_TEXT[r.plan_source]}</p>
        </div>
      ),
    },
    { key: "v", header: "Voice", cell: (r) => <span className="text-cw-muted">{r.voice || "—"}</span> },
    {
      key: "e",
      header: "",
      cell: (r) =>
        r.can_edit ? (
          <Button variant="ghost" size="sm" onClick={() => openEdit(r)} aria-label={`Edit ${r.number}`}>
            <Pencil aria-hidden /> Edit
          </Button>
        ) : null,
    },
  ];

  return (
    <div>
      <PageHeader
        title="Phone Numbers"
        helper="The numbers callers ring. Each one belongs to a workspace and is answered by one agent."
        actions={
          <div className="flex gap-2">
            {canAdd ? (
              <Button variant="secondary" onClick={openAdd}>
                <Plus aria-hidden /> Add a number we own
              </Button>
            ) : null}
            <Button onClick={() => setGetOpen(true)} disabled={!canTake}>
              <PhoneCall aria-hidden /> Get a number
            </Button>
          </div>
        }
      />

      {dir.isError ? (
        <Card>
          <ErrorState title="Couldn't load your numbers" error={dir.error} onRetry={() => dir.refetch()} />
        </Card>
      ) : (
        <>
          <section className="mb-6">
            <h2 className="mb-3 text-sm font-semibold text-cw-text">This workspace</h2>
            {dir.isLoading ? (
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                <Skeleton className="h-28 w-full" />
                <Skeleton className="h-28 w-full" />
              </div>
            ) : mine.length === 0 ? (
              <Card>
                <EmptyState
                  icon={Phone}
                  title="No number in this workspace yet"
                  helper="Pick one of the numbers we provide, choose the agent that answers it, and calls start coming in."
                  action={canTake ? <Button onClick={() => setGetOpen(true)}><PhoneCall aria-hidden /> Get a number</Button> : undefined}
                />
              </Card>
            ) : (
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {mine.map((r) => (
                  <Card key={r.phone_id} className="p-4">
                    <div className="flex items-start gap-3">
                      <span className="grid h-9 w-9 place-items-center rounded-cw-md bg-cw-brand-soft text-cw-brand">
                        <Hash className="h-4 w-4" aria-hidden />
                      </span>
                      <div className="min-w-0 flex-1">
                        <p className="font-semibold tabular-nums">{r.number}</p>
                        <p className="truncate text-xs text-cw-muted">Answered by {r.agent_name ?? "no agent yet"}</p>
                      </div>
                      <PlanBadge plan={r.plan} />
                    </div>
                    <div className="mt-3 flex items-center gap-2">
                      {r.assignment_active && r.agent_id ? <Badge tone="success" dot>Answering</Badge> : <Badge tone="warning">Not answering</Badge>}
                      {r.can_edit ? (
                        <Button variant="link" size="sm" className="ml-auto" onClick={() => openEdit(r)}>Change</Button>
                      ) : null}
                    </div>
                  </Card>
                ))}
              </div>
            )}
          </section>

          <Card>
            <CardHeader icon={Route} title="Number routing (all workspaces)" helper="Which workspace, plan and agent each number goes to. The plan picks the voice provider." />
            <DataTable
              columns={columns}
              rows={rows}
              rowKey={(r) => r.phone_id}
              loading={dir.isLoading}
              empty={<EmptyState icon={Route} title="No numbers yet" helper="Numbers you add appear here with their routing." />}
            />
          </Card>
        </>
      )}

      <Dialog
        open={!!form}
        onOpenChange={(o) => !o && setForm(null)}
        title={form?.phone_id ? `Edit ${form.number}` : "Add a number"}
        helper="Saving applies to the next call on this number."
        footer={
          <>
            <Button variant="secondary" onClick={() => setForm(null)}>Cancel</Button>
            <Button onClick={submit} loading={save.isPending}>Save and apply to live calls</Button>
          </>
        }
      >
        {form ? (
          <div className="space-y-4">
            <Field label="Phone number" htmlFor="did-number" helper={form.phone_id ? undefined : "A number Callwise owns on Exotel, digits only."}>
              <Input id="did-number" value={form.number} disabled={!!form.phone_id} onChange={(e) => setForm({ ...form, number: e.target.value })} />
            </Field>
            <Field label="Workspace" htmlFor="did-org">
              <Select value={form.organization_id} onValueChange={onOrgChange} ariaLabel="Workspace" options={editableOrgs.map((o) => ({ value: o.id, label: o.name }))} />
            </Field>
            <Field label="Plan" htmlFor="did-plan" helper={dir.data?.voice_labels?.[form.plan] ? `Voice: ${dir.data.voice_labels[form.plan]}` : undefined}>
              <Select
                value={form.plan}
                onValueChange={(v) => setForm({ ...form, plan: v as VoicePlan })}
                ariaLabel="Plan"
                options={[{ value: "standard", label: "Standard" }, { value: "premium", label: "Premium" }]}
              />
            </Field>
            <AgentPicker org={formOrg} value={form.agent_id} onChange={(v) => setForm({ ...form, agent_id: v })} />
            {formOrg?.knowledge.length ? (
              <fieldset>
                <legend className="mb-1.5 text-sm font-medium">Documents for this number</legend>
                <div className="max-h-40 space-y-1.5 overflow-auto rounded-cw-md border border-cw-border p-2">
                  {formOrg.knowledge.map((k) => (
                    <label key={k.id} className="flex items-center gap-2 text-sm">
                      <input
                        type="checkbox"
                        className="accent-[var(--cw-brand)]"
                        checked={form.knowledge_document_ids.includes(k.id)}
                        onChange={() =>
                          setForm({
                            ...form,
                            knowledge_document_ids: form.knowledge_document_ids.includes(k.id)
                              ? form.knowledge_document_ids.filter((x) => x !== k.id)
                              : [...form.knowledge_document_ids, k.id],
                          })
                        }
                      />
                      <span className="truncate">{k.title}</span>
                      <span className="ml-auto text-xs text-cw-subtle">{k.status}</span>
                    </label>
                  ))}
                </div>
              </fieldset>
            ) : null}
            {formError ? <p className="text-sm text-cw-danger" role="alert">{formError}</p> : null}
          </div>
        ) : null}
      </Dialog>

      <GetNumberDialog open={getOpen} onClose={() => setGetOpen(false)} org={currentOrg} available={dir.data?.available ?? []} />
    </div>
  );
}

/** Agent dropdown, or a clear way to make the first agent when the workspace has none. */
function AgentPicker({ org, value, onChange }: { org?: DIDOrgOption; value: string; onChange: (v: string) => void }) {
  const agents = org?.agents ?? [];
  if (!agents.length) {
    return (
      <div className="rounded-cw-md border border-dashed border-cw-border p-3">
        <p className="text-sm font-medium">Agent that answers</p>
        <p className="mt-0.5 text-xs text-cw-muted">This workspace has no agents yet. Create one first, then come back to give it this number.</p>
        <Button asChild size="sm" className="mt-2">
          <Link href="/dashboard?hire=1"><Bot aria-hidden /> Create an agent</Link>
        </Button>
      </div>
    );
  }
  return (
    <Field label="Agent that answers" htmlFor="did-agent">
      <Select
        value={value}
        onValueChange={onChange}
        ariaLabel="Agent that answers"
        placeholder="Choose an agent"
        options={agents.map((a) => ({ value: a.id, label: a.is_active ? a.name : `${a.name} (off)` }))}
      />
    </Field>
  );
}

function GetNumberDialog({ open, onClose, org, available }: { open: boolean; onClose: () => void; org?: DIDOrgOption; available: { number: string; plan: VoicePlan; voice: string }[] }) {
  const qc = useQueryClient();
  const [number, setNumber] = React.useState("");
  const [agentId, setAgentId] = React.useState("");
  const [error, setError] = React.useState<string | null>(null);
  const agents = org?.agents ?? [];
  const chosenAgent = agentId || agents.find((a) => a.is_active)?.id || "";
  const claim = useMutation({
    mutationFn: () => didDirectoryApi.claim({ organization_id: org!.id, number, agent_id: chosenAgent }),
    onSuccess: (next) => {
      qc.setQueryData(qk.didDirectory(), next);
      toast.success(`${number} is yours. Calls to it now go to your agent.`);
      setNumber("");
      setError(null);
      onClose();
    },
    onError: (e: Error) => setError(e.message || "Couldn't take that number."),
  });

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => !o && onClose()}
      title="Get a number"
      helper={org ? `Pick a number for ${org.name}. Callers who ring it reach your agent.` : undefined}
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button onClick={() => (number && chosenAgent ? claim.mutate() : setError(number ? "Choose the agent that answers this number." : "Pick a number first."))} loading={claim.isPending} disabled={!available.length || !agents.length}>
            Take this number
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {available.length === 0 ? (
          <EmptyState icon={Phone} title="No numbers free right now" helper="Tell the Callwise team and we'll add one for you, usually within a day." className="py-6" />
        ) : (
          <div>
            <p className="mb-2 text-sm font-medium">Numbers we provide</p>
            <div className="grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Available numbers">
              {available.map((n) => (
                <button
                  key={n.number}
                  role="radio"
                  aria-checked={number === n.number}
                  onClick={() => (setNumber(n.number), setError(null))}
                  className={`rounded-cw-lg border p-3 text-left ${number === n.number ? "border-cw-brand bg-cw-brand-soft" : "border-cw-border hover:bg-cw-surface-2"}`}
                >
                  <span className="flex items-center gap-2">
                    <span className="font-semibold tabular-nums">{n.number}</span>
                    <span className="ml-auto"><PlanBadge plan={n.plan} /></span>
                  </span>
                  <span className="mt-1 block truncate text-xs text-cw-muted">{n.voice}</span>
                </button>
              ))}
            </div>
          </div>
        )}
        <AgentPicker org={org} value={chosenAgent} onChange={(v) => (setAgentId(v), setError(null))} />
        <p className="rounded-cw-md border border-cw-border bg-cw-surface-2 p-3 text-xs text-cw-muted">
          Monthly rental is billed by the Callwise team for now. <Badge tone="warning" className="ml-1">Online payment coming soon</Badge>
          <br />The agent answers calls on this number. Calling people from it is off until outbound calling is allowed.
        </p>
        {error ? <p className="text-sm text-cw-danger" role="alert">{error}</p> : null}
      </div>
    </Dialog>
  );
}
