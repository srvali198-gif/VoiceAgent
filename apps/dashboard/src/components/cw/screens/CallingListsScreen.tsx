"use client";

import * as React from "react";
import { useQuery } from "@tanstack/react-query";
import { Ban, ListChecks, Lock, PhoneOutgoing, Plus, Upload } from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import { Badge, Button, Card, CardBody, CardHeader, DataTable, Dialog, Drawer, EmptyState, ErrorState, Field, Input, Skeleton, type Column } from "@/components/cw/ui";
import { formatWhen, maskNumber } from "@/components/cw/domain/badges";
import { outboundApi, type OutboundList, type OutboundPerson } from "@/lib/api/outboundApi";
import { useOrgId } from "@/lib/query/hooks";

/**
 * Calling Lists. Data: GET outbound/status, GET outbound/lists, GET outbound/lists/{id}.
 * Outbound calling stays blocked: this screen never creates a list or dials. The "New list" form
 * lets an owner prepare a list and see the consent rule, but saving is locked while calling is off.
 */
export default function CallingListsScreen() {
  const orgId = useOrgId();
  const status = useQuery({ queryKey: ["outbound-calling-status", orgId], queryFn: () => outboundApi.status(orgId!), enabled: !!orgId });
  const lists = useQuery({ queryKey: ["outbound-lists", orgId], queryFn: () => outboundApi.lists(orgId!), enabled: !!orgId });
  const [open, setOpen] = React.useState<string | null>(null);
  const [newList, setNewList] = React.useState(false);

  const columns: Column<OutboundList>[] = [
    { key: "n", header: "List", cell: (l) => <div><p className="font-medium">{l.name}</p><p className="text-xs text-cw-muted">{l.purpose}</p></div> },
    { key: "p", header: "People", cell: (l) => <span className="tabular-nums">{l.total_rows}</span> },
    { key: "d", header: "Done", cell: (l) => <span className="tabular-nums">{l.progress.done} / {l.scheduled}</span> },
    { key: "s", header: "Status", cell: (l) => (l.status === "cancelled" ? <Badge>Cancelled</Badge> : <Badge tone="warning">Waiting</Badge>) },
    { key: "w", header: "Created", cell: (l) => <span className="text-cw-muted">{formatWhen(l.created_at ?? undefined)}</span> },
  ];

  return (
    <div>
      <PageHeader
        title="Calling Lists"
        helper="Lists of people your agent will call, once outbound calling is allowed."
        badge={<Badge tone="danger"><Lock className="mr-1 h-3 w-3" aria-hidden />Blocked</Badge>}
        actions={<Button variant="secondary" onClick={() => setNewList(true)}><Plus aria-hidden /> New list</Button>}
      />

      <Card className="mb-6">
        <CardHeader icon={Ban} title="Outbound calling is off" helper="Your agents only answer calls right now. Nobody on a list will be dialled." />
        <CardBody className="space-y-2 text-sm text-cw-muted">
          <p>Before it can be switched on we need DLT registration, a paid Exotel outbound plan and a legal check of the opening line. Callwise will turn it on with you.</p>
          {status.isLoading ? (
            <Skeleton className="h-5 w-72" />
          ) : status.data ? (
            <p className="text-xs">
              When on: calls only {status.data.calling_hours.start}–{status.data.calling_hours.end} ({status.data.calling_hours.timezone}), {status.data.calls_at_once} at a time, up to {status.data.tries_per_person} tries per person, {status.data.max_rows.toLocaleString("en-IN")} people per list.
            </p>
          ) : null}
        </CardBody>
      </Card>

      <Card>
        <CardHeader icon={ListChecks} title="Your lists" helper="Lists made earlier, with how far each got." />
        {lists.isError ? (
          <ErrorState title="Couldn't load lists" error={lists.error} onRetry={() => lists.refetch()} />
        ) : (
          <DataTable
            columns={columns}
            rows={lists.data}
            rowKey={(l) => l.id}
            loading={lists.isLoading}
            onRowClick={(l) => setOpen(l.id)}
            empty={<EmptyState icon={PhoneOutgoing} title="No calling lists" helper="A list is a spreadsheet of names and numbers, each with their consent to be called." />}
          />
        )}
      </Card>

      <ListDrawer id={open} onClose={() => setOpen(null)} />
      <NewListDialog open={newList} onClose={() => setNewList(false)} />
    </div>
  );
}

function ListDrawer({ id, onClose }: { id: string | null; onClose: () => void }) {
  const orgId = useOrgId();
  const d = useQuery({ queryKey: ["outbound-list", orgId, id], queryFn: () => outboundApi.detail(orgId!, id!), enabled: !!orgId && !!id });
  const columns: Column<OutboundPerson>[] = [
    { key: "n", header: "Name", cell: (p) => p.name || "—" },
    { key: "p", header: "Phone", cell: (p) => <span className="tabular-nums">{maskNumber(p.phone)}</span> },
    { key: "s", header: "Status", cell: (p) => <span className="capitalize">{p.status.replace(/_/g, " ")}</span> },
    { key: "t", header: "Tries", cell: (p) => `${p.tries}/${p.max_tries}` },
  ];
  return (
    <Drawer open={!!id} onOpenChange={(o) => !o && onClose()} title={d.data?.name ?? "Calling list"} helper={d.data?.purpose}>
      {d.isLoading ? (
        <Skeleton className="h-40 w-full" />
      ) : d.isError ? (
        <ErrorState title="Couldn't load this list" error={d.error} onRetry={() => d.refetch()} />
      ) : d.data ? (
        <div className="space-y-4">
          <DataTable columns={columns} rows={d.data.people} rowKey={(p) => `${p.row}-${p.phone}`} empty={<EmptyState icon={ListChecks} title="Nobody on this list" helper="People added to the list show here." />} />
          {d.data.skipped_people.length ? (
            <div>
              <p className="mb-1 text-sm font-medium">Left out ({d.data.skipped_people.length})</p>
              <ul className="space-y-1 text-xs text-cw-muted">
                {d.data.skipped_people.map((s) => (
                  <li key={s.row}>Row {s.row}: {s.name || "—"} ••{s.phone_last4} · {s.reason}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}
    </Drawer>
  );
}

function NewListDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [name, setName] = React.useState("");
  const [rows, setRows] = React.useState("");
  const [consent, setConsent] = React.useState(false);
  const people = rows
    .split("\n")
    .map((l) => l.split(",").map((x) => x.trim()))
    .filter((p) => p.some(Boolean));
  return (
    <Dialog
      open={open}
      onOpenChange={(o) => !o && onClose()}
      title="New calling list"
      helper="Prepare a list. Saving is locked while outbound calling is off."
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>Close</Button>
          <Button disabled title="Outbound calling is blocked">
            <Lock aria-hidden /> Save list (blocked)
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="List name" htmlFor="ol-name">
          <Input id="ol-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Open-day visitors, Dec" />
        </Field>
        <Field label="People, one per line: name, phone" htmlFor="ol-rows" helper={`${people.length} ${people.length === 1 ? "person" : "people"}`}>
          <textarea
            id="ol-rows"
            rows={5}
            value={rows}
            onChange={(e) => setRows(e.target.value)}
            placeholder={"Ravi, 98xxxxxx01\nSita, 98xxxxxx02"}
            className="w-full rounded-cw-md border border-cw-border bg-cw-surface px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]"
          />
        </Field>
        <p className="flex items-center gap-2 text-xs text-cw-subtle"><Upload className="h-3.5 w-3.5" aria-hidden /> Spreadsheet upload is coming soon.</p>
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1 accent-[var(--cw-brand)]" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
          <span>Everyone on this list asked us to call them or agreed to be called, and nobody is on the DND register without that consent.</span>
        </label>
      </div>
    </Dialog>
  );
}
