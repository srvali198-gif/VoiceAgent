"use client";

import * as React from "react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import {
  Bot,
  Clock,
  Globe,
  Hash,
  Languages,
  Lock,
  MessageCircle,
  Mic2,
  PenSquare,
  Plus,
  Rocket,
  ShieldCheck,
  UserCheck,
  PlayCircle,
} from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import { Badge, Button, Card, CardBody, CardHeader, Drawer, EmptyState, ErrorState, Skeleton, Tabs, toast } from "@/components/cw/ui";
import { AgentStatusBadge, PlanBadge } from "@/components/cw/domain/badges";
import { CreateAgentWizard } from "@/components/cw/domain/CreateAgentWizard";
import { ApiError } from "@/lib/api/client";
import { agentStatus, qk, useAgents, useCredits, useNumbers, useOrg, usePublishAgent, type Agent } from "@/lib/query/hooks";

const LANG: Record<string, string> = { "en-IN": "English", "hi-IN": "Hindi", "te-IN": "Telugu", "ta-IN": "Tamil", "kn-IN": "Kannada" };
const langName = (c?: string) => (c ? LANG[c] ?? c : "—");

type Filter = "all" | "published" | "draft" | "archived";

/** Plan for an agent: its own pin (custom_settings.plan) wins, else the org wallet plan. Same order as resolve-did. */
function agentPlan(a: Agent, orgPlan?: string) {
  const pin = a.config?.custom_settings?.plan;
  return typeof pin === "string" && pin ? pin : orgPlan ?? "standard";
}

function voiceLabel(a: Agent) {
  const cs = a.config?.custom_settings as Record<string, unknown> | undefined;
  const v = cs?.agent_voice as Record<string, unknown> | undefined;
  const name = (v?.persona_name as string) || (v?.speaker as string) || (v?.voice_id as string);
  return name ? String(name) : "Plan default voice";
}

export default function AgentsScreen() {
  const router = useRouter();
  const params = useSearchParams();
  const qc = useQueryClient();
  const { orgId, orgName } = useOrg();
  const agents = useAgents();
  const credits = useCredits();
  const numbers = useNumbers();
  const publish = usePublishAgent();
  const [filter, setFilter] = React.useState<Filter>("all");
  const [createOpen, setCreateOpen] = React.useState(params?.get("create") === "1");
  const selectedId = params?.get("agent") ?? null;

  // The old editor (and the create wizard) announce saves with this event; refetch the one agents query.
  React.useEffect(() => {
    const onSaved = () => qc.invalidateQueries({ queryKey: qk.agents(orgId) });
    window.addEventListener("swaram-agent-saved", onSaved);
    return () => window.removeEventListener("swaram-agent-saved", onSaved);
  }, [qc, orgId]);

  const all = agents.data ?? [];
  const counts = {
    all: all.filter((a) => agentStatus(a) !== "archived").length,
    published: all.filter((a) => agentStatus(a) === "published").length,
    draft: all.filter((a) => agentStatus(a) === "draft").length,
    archived: all.filter((a) => agentStatus(a) === "archived").length,
  };
  // Archived agents never show in "All" (PR 33/38 rule): edits there don't reach live calls.
  const shown = all.filter((a) => (filter === "all" ? agentStatus(a) !== "archived" : agentStatus(a) === filter));
  const drafts = all.filter((a) => agentStatus(a) === "draft");
  const selected = all.find((a) => a.id === selectedId) ?? null;

  const setSelected = (id: string | null) => {
    const q = new URLSearchParams(params?.toString());
    if (id) q.set("agent", id);
    else q.delete("agent");
    router.replace(`/dashboard/agents${q.toString() ? `?${q}` : ""}`, { scroll: false });
  };

  const doPublish = (a: Agent) =>
    publish.mutate(a.id, {
      onSuccess: () => toast.success(`${a.name} is now answering live calls in ${orgName ?? "this organization"}.`),
      onError: (e) => toast.error(e instanceof ApiError ? e.message : `Couldn't publish ${a.name}.`),
    });

  const numbersFor = (agentId: string) => (numbers.data ?? []).filter((n) => n.agent_id === agentId);

  return (
    <div className={drafts.length ? "pb-24" : undefined}>
      <PageHeader
        title="AI Agents"
        helper={`The voice agents that answer calls${orgName ? ` for ${orgName}` : ""}. Click one to see how it's set up.`}
        actions={
          <Button onClick={() => setCreateOpen(true)}>
            <Plus aria-hidden /> Hire an agent
          </Button>
        }
      />

      <div className="mb-4">
        <Tabs
          value={filter}
          onValueChange={(v) => setFilter(v as Filter)}
          tabs={[
            { value: "all", label: "All", count: agents.data ? counts.all : undefined },
            { value: "published", label: "Live", count: agents.data ? counts.published : undefined },
            { value: "draft", label: "Drafts", count: agents.data ? counts.draft : undefined },
            { value: "archived", label: "Archived", count: agents.data ? counts.archived : undefined },
          ]}
        />
        {filter === "archived" && (
          <p className="mt-2 text-xs text-cw-muted">Archived agents don&apos;t answer calls and can&apos;t be edited. They&apos;re kept for history only.</p>
        )}
      </div>

      {agents.isLoading ? (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {[0, 1, 2].map((i) => (
            <Card key={i} className="p-4">
              <Skeleton className="mb-3 h-5 w-40" />
              <Skeleton className="mb-2 h-3 w-full" />
              <Skeleton className="h-3 w-2/3" />
            </Card>
          ))}
        </div>
      ) : agents.isError ? (
        <Card>
          <ErrorState title="Couldn't load your agents" error={agents.error} onRetry={() => agents.refetch()} />
        </Card>
      ) : shown.length === 0 ? (
        <Card>
          <EmptyState
            icon={Bot}
            title={filter === "all" ? "No agents yet" : filter === "draft" ? "No drafts" : filter === "archived" ? "Nothing archived" : "No live agents"}
            helper={
              filter === "all" || filter === "published"
                ? "Hire an agent: pick a template, tell it what your business does, and choose a voice. It starts as a draft until you apply it to live calls."
                : filter === "draft"
                  ? "Changes you save without publishing wait here until you apply them to live calls."
                  : "Agents you retire move here."
            }
            action={
              filter === "all" || filter === "published" ? (
                <Button size="sm" onClick={() => setCreateOpen(true)}>
                  <Plus aria-hidden /> Hire an agent
                </Button>
              ) : undefined
            }
          />
        </Card>
      ) : (
        <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {shown.map((a) => {
            const st = agentStatus(a);
            const nums = numbersFor(a.id);
            return (
              <Card key={a.id} className="flex flex-col transition-shadow hover:shadow-cw-lg">
                <button
                  type="button"
                  onClick={() => setSelected(a.id)}
                  className="flex-1 rounded-cw-lg text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]"
                  aria-label={`Open ${a.name}`}
                >
                  <CardHeader
                    icon={Bot}
                    title={a.name}
                    helper={a.description || "No description yet."}
                    badge={<AgentStatusBadge status={st} active={a.is_active} />}
                  />
                  <CardBody className="space-y-1.5 text-xs text-cw-muted">
                    <div className="flex items-center gap-2">
                      <PlanBadge plan={agentPlan(a, credits.data?.plan)} />
                      <span className="flex items-center gap-1">
                        <Mic2 className="h-3.5 w-3.5" aria-hidden /> {voiceLabel(a)}
                      </span>
                    </div>
                    <div className="flex items-center gap-1">
                      <Hash className="h-3.5 w-3.5" aria-hidden />
                      {numbers.isLoading ? "…" : nums.length ? nums.map((n) => n.number).join(", ") : "No phone number yet"}
                    </div>
                  </CardBody>
                </button>
              </Card>
            );
          })}
        </div>
      )}

      {/* Publish dock: drafts wait here until applied to live calls */}
      {drafts.length > 0 && (
        <div className="fixed inset-x-0 bottom-0 z-20 border-t border-cw-border bg-cw-surface/95 backdrop-blur lg:pl-[var(--cw-sidebar-w)]">
          <div className="mx-auto flex max-w-[1280px] flex-wrap items-center gap-3 px-4 py-3 lg:px-8">
            <Rocket className="h-4 w-4 text-cw-warning" aria-hidden />
            <p className="flex-1 text-sm text-cw-text">
              {drafts.length === 1 ? `${drafts[0].name} has` : `${drafts.length} agents have`} saved changes that callers don&apos;t hear yet.
            </p>
            {drafts.slice(0, 3).map((d) => (
              <Button key={d.id} size="sm" loading={publish.isPending && publish.variables === d.id} onClick={() => doPublish(d)}>
                Apply {drafts.length > 1 ? d.name : ""} to live calls
              </Button>
            ))}
          </div>
        </div>
      )}

      <AgentDrawer
        agent={selected}
        plan={selected ? agentPlan(selected, credits.data?.plan) : undefined}
        numbers={selected ? numbersFor(selected.id).map((n) => n.number) : []}
        orgName={orgName}
        onClose={() => setSelected(null)}
        onPublish={doPublish}
        publishing={publish.isPending}
      />

      <CreateAgentWizard
        key={createOpen ? "open" : "closed"}
        open={createOpen}
        onClose={() => {
          setCreateOpen(false);
          if (params?.get("create")) router.replace("/dashboard/agents", { scroll: false });
        }}
        onCreated={(id) => setSelected(id)}
      />
    </div>
  );
}

function Row({ icon: Icon, label, children }: { icon: React.ComponentType<{ className?: string }>; label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-start gap-3 py-2.5">
      <Icon className="mt-0.5 h-4 w-4 shrink-0 text-cw-subtle" aria-hidden />
      <span className="w-36 shrink-0 text-sm text-cw-muted">{label}</span>
      <span className="min-w-0 flex-1 text-sm text-cw-text">{children}</span>
    </div>
  );
}

function AgentDrawer({
  agent,
  plan,
  numbers,
  orgName,
  onClose,
  onPublish,
  publishing,
}: {
  agent: Agent | null;
  plan?: string;
  numbers: string[];
  orgName?: string;
  onClose: () => void;
  onPublish: (a: Agent) => void;
  publishing: boolean;
}) {
  const c = agent?.config;
  const st = agent ? agentStatus(agent) : "published";
  const archived = st === "archived";
  const editHref = (tab?: string) => `/dashboard/agents/classic?agent=${agent?.id}${tab ? `&tab=${tab}` : ""}`;

  return (
    <Drawer
      open={!!agent}
      onOpenChange={(o) => !o && onClose()}
      title={agent?.name ?? ""}
      helper={orgName ? `In ${orgName}` : undefined}
      footer={
        agent && !archived ? (
          <>
            {st === "draft" && (
              <Button loading={publishing} onClick={() => onPublish(agent)}>
                <Rocket aria-hidden /> Apply to live calls
              </Button>
            )}
            <Button asChild variant="secondary">
              <Link href={editHref()}>
                <PenSquare aria-hidden /> Edit agent
              </Link>
            </Button>
          </>
        ) : undefined
      }
    >
      {agent && (
        <div className="space-y-4">
          <div className="flex flex-wrap gap-2">
            <AgentStatusBadge status={st} active={agent.is_active} />
            <PlanBadge plan={plan} />
          </div>
          {archived && (
            <div className="rounded-cw border border-cw-border bg-cw-surface-2 p-3 text-xs text-cw-muted">
              This agent is archived. It doesn&apos;t answer calls, and voice or setting changes are blocked so they can&apos;t be saved to the wrong agent by mistake.
            </div>
          )}

          <Card>
            <CardHeader icon={Bot} title="Setup" helper="What callers get when they ring this agent." />
            <CardBody className="divide-y divide-cw-border pt-0">
              <Row icon={Hash} label="Phone numbers">{numbers.length ? numbers.join(", ") : "None yet"}</Row>
              <Row icon={Languages} label="Starts in">{langName(c?.primary_language || c?.language_code)}</Row>
              <Row icon={Globe} label="Can switch to">
                {c?.supported_languages?.length ? c.supported_languages.map(langName).join(", ") : "—"}
              </Row>
              <Row icon={MessageCircle} label="Greeting">{c?.welcome_message || "—"}</Row>
              <Row icon={Clock} label="Longest call">
                {c?.max_call_duration_seconds ? `${Math.round(c.max_call_duration_seconds / 60)} minutes` : "—"}
              </Row>
              <Row icon={UserCheck} label="Human handoff">
                {c?.human_handoff_enabled ? "On, when the caller asks or the agent doesn't know" : "Off"}
              </Row>
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              icon={Mic2}
              title="Voice & Library"
              helper="The voice callers hear. Change it in the editor, where the banner shows which agent and organization you're editing."
              action={
                !archived ? (
                  <Button asChild size="sm" variant="secondary">
                    <Link href={editHref("voice")}>Change voice</Link>
                  </Button>
                ) : undefined
              }
            />
            <CardBody className="pt-0 text-sm text-cw-text">{voiceLabel(agent)}</CardBody>
          </Card>

          <Card>
            <CardHeader icon={ShieldCheck} title="Guardrails" helper="Always on for every agent. These can't be turned off here." />
            <CardBody className="space-y-2 pt-0 text-sm">
              {[
                // Mirrors jarvis-voice-engine/app/compliance (prompt_rules.py + notice.py), applied on every call.
                ["Says it is an AI assistant", "On"],
                ["Recording notice at the start of the call", "On"],
                ["Never invents facts; offers a human instead", "On"],
                ["Never asks for Aadhaar, bank, card or OTP", "On"],
                ["Saves details only after the caller says yes", "On"],
                ["Outbound calling", "Blocked"],
              ].map(([label, value]) => (
                <div key={label} className="flex items-center gap-2">
                  <Lock className="h-3.5 w-3.5 text-cw-subtle" aria-hidden />
                  <span className="flex-1">{label}</span>
                  <Badge tone="success">{value}</Badge>
                </div>
              ))}
            </CardBody>
          </Card>

          <Card>
            <CardHeader
              icon={PlayCircle}
              title="Simulate a call"
              helper="Talk to the agent in your browser before callers do."
              badge={<Badge tone="neutral">Coming soon</Badge>}
            />
          </Card>
        </div>
      )}
    </Drawer>
  );
}
