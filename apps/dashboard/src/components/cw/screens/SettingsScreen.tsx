"use client";

import * as React from "react";
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Building2, CreditCard, Database, KeyRound, Lock, Moon, Plug, Shield, Sun, Users } from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import { Badge, Button, Card, CardBody, CardHeader, DataTable, EmptyState, ErrorState, Field, Input, Skeleton, Tabs, toast, type Column } from "@/components/cw/ui";
import { formatWhen } from "@/components/cw/domain/badges";
import { usePalette } from "@/context/PaletteContext";
import { organizationsApi } from "@/lib/api/organizationsApi";
import { privacyApi, type OrgMember, type RetentionPolicy } from "@/lib/api/privacyApi";
import { whatsappApi } from "@/lib/api/whatsappApi";
import { useCredits, useDIDDirectory, useOrg, useOrgId, useOutboundStatus } from "@/lib/query/hooks";

const TABS = [
  { value: "org", label: "Organization" },
  { value: "prefs", label: "Preferences" },
  { value: "team", label: "Team" },
  { value: "billing", label: "Billing" },
  { value: "systems", label: "Connections" },
  { value: "security", label: "Security & data" },
];

/**
 * Settings. Real saves only: PATCH /organizations/{id} (org profile), theme in PaletteContext.
 * Read-only: members, retention policies, data inventory, connection status. Everything else is marked.
 */
export default function SettingsScreen() {
  const [tab, setTab] = React.useState("org");
  return (
    <div>
      <PageHeader title="Settings" helper="Your organization, team, connections and data rules." />
      <div className="mb-5 overflow-x-auto">
        <Tabs value={tab} onValueChange={setTab} tabs={TABS} />
      </div>
      {tab === "org" && <OrgTab />}
      {tab === "prefs" && <PrefsTab />}
      {tab === "team" && <TeamTab />}
      {tab === "billing" && <BillingTab />}
      {tab === "systems" && <SystemsTab />}
      {tab === "security" && <SecurityTab />}
    </div>
  );
}

function OrgTab() {
  const orgId = useOrgId();
  const qc = useQueryClient();
  const org = useQuery({ queryKey: ["organization", orgId], queryFn: () => organizationsApi.getOrganization(orgId!), enabled: !!orgId });
  if (org.isLoading) return <Skeleton className="h-80 w-full" />;
  if (org.isError || !org.data) return <Card><ErrorState title="Couldn't load your organization" error={org.error} onRetry={() => org.refetch()} /></Card>;
  return <OrgForm key={org.data.updated_at} initial={org.data} onSaved={() => qc.invalidateQueries({ queryKey: ["organization", orgId] })} />;
}

function OrgForm({ initial, onSaved }: { initial: Awaited<ReturnType<typeof organizationsApi.getOrganization>>; onSaved: () => void }) {
  const orgId = useOrgId();
  const [f, setF] = React.useState({
    name: initial.name,
    website: initial.website ?? "",
    timezone: initial.timezone,
    primary_contact_name: initial.primary_contact_name ?? "",
    primary_contact_phone: initial.primary_contact_phone ?? "",
    primary_contact_email: initial.primary_contact_email ?? "",
  });
  const save = useMutation({
    mutationFn: () => organizationsApi.updateOrganization(orgId!, f),
    onSuccess: () => (toast.success("Organization saved"), onSaved()),
    onError: (e: Error) => toast.error(e.message || "Couldn't save. Only owners and admins can change this."),
  });
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement>) => setF({ ...f, [k]: e.target.value });
  return (
    <Card>
      <CardHeader icon={Building2} title="Organization" helper="Shown to your team. Agents use their own greeting, not this name." />
      <CardBody>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name" htmlFor="o-name"><Input id="o-name" value={f.name} onChange={set("name")} /></Field>
          <Field label="Website" htmlFor="o-web"><Input id="o-web" value={f.website} onChange={set("website")} placeholder="https://" /></Field>
          <Field label="Time zone" htmlFor="o-tz" helper="Used for call times and reports."><Input id="o-tz" value={f.timezone} onChange={set("timezone")} /></Field>
          <Field label="Contact person" htmlFor="o-cn"><Input id="o-cn" value={f.primary_contact_name} onChange={set("primary_contact_name")} /></Field>
          <Field label="Contact phone" htmlFor="o-cp"><Input id="o-cp" value={f.primary_contact_phone} onChange={set("primary_contact_phone")} /></Field>
          <Field label="Contact email" htmlFor="o-ce"><Input id="o-ce" type="email" value={f.primary_contact_email} onChange={set("primary_contact_email")} /></Field>
        </div>
        <div className="mt-5 flex justify-end">
          <Button onClick={() => save.mutate()} loading={save.isPending} disabled={f.name.trim().length < 2}>Save</Button>
        </div>
      </CardBody>
    </Card>
  );
}

function PrefsTab() {
  const { mode, setMode } = usePalette();
  return (
    <Card>
      <CardHeader icon={Sun} title="Look" helper="Saved on this browser." />
      <CardBody className="space-y-5">
        <div className="flex gap-2" role="radiogroup" aria-label="Theme">
          {([{ v: "light", icon: Sun, l: "Light" }, { v: "dark", icon: Moon, l: "Dark" }] as const).map((o) => (
            <button
              key={o.v}
              role="radio"
              aria-checked={mode === o.v}
              onClick={() => setMode(o.v)}
              className={`flex items-center gap-2 rounded-cw-lg border px-4 py-3 text-sm ${mode === o.v ? "border-cw-brand bg-cw-brand-soft" : "border-cw-border hover:bg-cw-surface-2"}`}
            >
              <o.icon className="h-4 w-4" aria-hidden /> {o.l}
            </button>
          ))}
        </div>
        <div className="flex items-center justify-between rounded-cw-md border border-cw-border p-3 text-sm">
          <span>Dashboard language</span>
          <Badge>Coming soon</Badge>
        </div>
      </CardBody>
    </Card>
  );
}

function TeamTab() {
  const orgId = useOrgId();
  const { user } = useOrg();
  const m = useQuery({ queryKey: ["members", orgId], queryFn: () => privacyApi.members(orgId!), enabled: !!orgId });
  const columns: Column<OrgMember>[] = [
    { key: "n", header: "Name", cell: (x) => <span className="font-medium">{x.user?.full_name || x.user?.email || "—"}{x.user_id === user?.id ? <Badge className="ml-2">You</Badge> : null}</span> },
    { key: "e", header: "Email", cell: (x) => <span className="text-cw-muted">{x.user?.email ?? "—"}</span> },
    { key: "r", header: "Role", cell: (x) => <span className="capitalize">{x.role}</span> },
    { key: "j", header: "Joined", cell: (x) => <span className="text-cw-muted">{formatWhen(x.created_at)}</span> },
  ];
  return (
    <Card>
      <CardHeader icon={Users} title="Team" helper="People who can sign in to this organization." action={<Button size="sm" variant="secondary" disabled>Invite (coming soon)</Button>} />
      {m.isError ? (
        <ErrorState title="Couldn't load the team" error={m.error} onRetry={() => m.refetch()} />
      ) : (
        <DataTable columns={columns} rows={m.data} rowKey={(x) => x.id} loading={m.isLoading} empty={<EmptyState icon={Users} title="Just you for now" helper="Inviting teammates is coming soon." />} />
      )}
    </Card>
  );
}

function BillingTab() {
  const c = useCredits();
  return (
    <Card>
      <CardHeader icon={CreditCard} title="Billing" helper="Credits, top-ups and your call history live in Usage & Credits." />
      <CardBody className="flex flex-wrap items-center gap-3">
        {c.data ? (
          <p className="text-sm">
            Balance <span className="font-semibold">₹{c.data.balance_rupees.toLocaleString("en-IN")}</span> · {c.data.plan === "premium" ? "Premium" : "Standard"} at ₹{c.data.rate_rupees}/min
          </p>
        ) : (
          <Skeleton className="h-5 w-56" />
        )}
        <Button asChild variant="secondary" size="sm" className="ml-auto"><Link href="/dashboard/billing">Open Usage & Credits</Link></Button>
        <div className="w-full text-xs text-cw-muted">GST invoices: <Badge>Coming soon</Badge></div>
      </CardBody>
    </Card>
  );
}

function SystemsTab() {
  const orgId = useOrgId();
  const dir = useDIDDirectory();
  const out = useOutboundStatus();
  const credits = useCredits();
  const wa = useQuery({ queryKey: ["wa-onboarding", orgId], queryFn: () => whatsappApi.onboardingConfig(orgId!), enabled: !!orgId, retry: false });
  const numbers = (dir.data?.numbers ?? []).filter((n) => n.organization_id === orgId);
  const rows: { name: string; helper: string; badge: React.ReactNode }[] = [
    { name: "Phone (Exotel)", helper: numbers.length ? `${numbers.length} number${numbers.length > 1 ? "s" : ""} answering` : "No number in this workspace", badge: dir.isLoading ? <Skeleton className="h-5 w-16" /> : numbers.length ? <Badge tone="success">Connected</Badge> : <Badge tone="warning">Not set up</Badge> },
    { name: "Voice & language (Sarvam / ElevenLabs)", helper: "Keys are kept on the server by Callwise, never in the browser.", badge: <Badge>Managed by Callwise</Badge> },
    { name: "WhatsApp Business", helper: wa.data?.integration?.display_phone_number ?? "Connect from the WhatsApp page.", badge: wa.isLoading ? <Skeleton className="h-5 w-16" /> : wa.data?.integration?.connected ? <Badge tone="success">Connected</Badge> : <Badge>Not connected</Badge> },
    { name: "Online payments (Razorpay)", helper: "For adding credits yourself.", badge: credits.data?.online_payments_enabled ? <Badge tone="success">On</Badge> : <Badge>Coming soon</Badge> },
    { name: "Outbound calling", helper: "Your agents only answer calls.", badge: out.data?.outbound_enabled ? <Badge tone="warning">On</Badge> : <Badge tone="danger">Blocked</Badge> },
  ];
  return (
    <Card>
      <CardHeader icon={Plug} title="Connections" helper="The services your agents use. Status is read live." />
      <ul className="divide-y divide-cw-border">
        {rows.map((r) => (
          <li key={r.name} className="flex items-center gap-3 px-4 py-3">
            <KeyRound className="h-4 w-4 shrink-0 text-cw-subtle" aria-hidden />
            <div className="min-w-0 flex-1">
              <p className="text-sm font-medium">{r.name}</p>
              <p className="truncate text-xs text-cw-muted">{r.helper}</p>
            </div>
            {r.badge}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function SecurityTab() {
  const orgId = useOrgId();
  const ret = useQuery({ queryKey: ["retention", orgId], queryFn: () => privacyApi.retention(orgId!), enabled: !!orgId });
  const inv = useQuery({ queryKey: ["data-inventory", orgId], queryFn: () => privacyApi.inventory(orgId!), enabled: !!orgId });
  const columns: Column<RetentionPolicy>[] = [
    { key: "c", header: "What", cell: (r) => <span className="capitalize">{r.data_category.replace(/_/g, " ")}</span> },
    { key: "d", header: "Kept for", cell: (r) => (r.retention_days ? `${r.retention_days} days` : "Until you delete it") },
    { key: "p", header: "Why", cell: (r) => <span className="text-xs text-cw-muted">{r.purpose ?? "—"}</span> },
  ];
  return (
    <div className="space-y-4">
      <Card>
        <CardHeader icon={Lock} title="Sign-in security" helper="How people sign in to this dashboard." />
        <CardBody className="space-y-2 text-sm">
          <div className="flex items-center justify-between rounded-cw-md border border-cw-border p-3"><span>Two-step sign-in (2FA)</span><Badge>Coming soon</Badge></div>
        </CardBody>
      </Card>
      <Card>
        <CardHeader icon={Database} title="How long we keep data" helper="Your retention rules under India's DPDP Act." badge={<Badge>Automatic deletion coming soon</Badge>} />
        {ret.isError ? (
          <ErrorState title="Couldn't load retention rules" error={ret.error} onRetry={() => ret.refetch()} />
        ) : (
          <DataTable columns={columns} rows={ret.data} rowKey={(r) => r.data_category} loading={ret.isLoading} empty={<EmptyState icon={Database} title="No rules set" helper="Callwise will add the default rules for your organization." />} />
        )}
      </Card>
      <Card>
        <CardHeader icon={Shield} title="Your data" helper="What personal data we store, and your rights over it." />
        <CardBody className="space-y-2 text-sm">
          <p className="text-cw-muted">{inv.isLoading ? "Counting…" : inv.data ? `${inv.data.length} kinds of personal data are listed in our data inventory.` : "The data inventory isn't available right now."}</p>
          <div className="flex items-center justify-between rounded-cw-md border border-cw-border p-3"><span>Download all your data (DPDP export)</span><Badge>Coming soon</Badge></div>
          <div className="flex items-center justify-between rounded-cw-md border border-cw-border p-3"><span>Caller asks to delete their data</span><Badge>Handled by Callwise on request</Badge></div>
        </CardBody>
      </Card>
    </div>
  );
}
