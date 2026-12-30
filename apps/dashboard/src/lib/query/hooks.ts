"use client";

import type { PaginatedResponse } from "@/types/backend";

/**
 * Callwise data layer: one TanStack Query hook per backend area.
 *
 * Rules (stage 1 of the redesign):
 * - Components never fetch directly; they call these hooks.
 * - Every piece of server data has ONE query key and ONE hook. Mutations invalidate that key
 *   instead of keeping a second copy in component state (the drift that broke voice picks).
 * - The active organization comes only from useOrgId() (AuthContext), so every request carries
 *   the same X-Organization-Id the header org switcher shows.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@/context/AuthContext";
import { agentsApi } from "@/lib/api/agentsApi";
import { callsApi, type ListCallsParams } from "@/lib/api/callsApi";
import { creditsApi } from "@/lib/api/creditsApi";
import { usageApi } from "@/lib/api/usageApi";
import { didDirectoryApi } from "@/lib/api/didDirectoryApi";
import { knowledgeApi } from "@/lib/api/knowledgeApi";
import { handoffApi } from "@/lib/api/handoffApi";
import { leadsApi, type ListLeadsParams } from "@/lib/api/leadsApi";
import type { AgentConfigResponse, AgentResponse } from "@/types/backend";

/* ── Org (single source for the active organization) ──────────────── */

export function useOrgId(): string | undefined {
  const { activeOrg } = useAuth();
  return activeOrg?.organization_id || activeOrg?.id || undefined;
}

export function useOrg() {
  const { activeOrg, organizations, switchOrganization, user, isLoading } = useAuth();
  const qc = useQueryClient();
  return {
    orgId: activeOrg?.organization_id || activeOrg?.id,
    orgName: activeOrg?.organization_name,
    organizations,
    user,
    isLoading,
    switchOrganization: (orgId: string) => {
      switchOrganization(orgId);
      // Everything below is org-scoped; drop it so nothing from the old org is shown.
      qc.removeQueries({ predicate: (q) => q.queryKey[0] !== "did-directory" });
    },
  };
}

export const qk = {
  agents: (orgId?: string) => ["agents", orgId] as const,
  agent: (orgId?: string, agentId?: string) => ["agents", orgId, agentId] as const,
  calls: (orgId?: string, params?: ListCallsParams) => ["calls", orgId, params ?? {}] as const,
  call: (orgId?: string, callId?: string) => ["call", orgId, callId] as const,
  credits: (orgId?: string) => ["credits", orgId] as const,
  usage: (orgId?: string, from?: string, to?: string) => ["usage", orgId, from, to] as const,
  didDirectory: () => ["did-directory"] as const,
  knowledge: (orgId?: string) => ["knowledge", orgId] as const,
  handoff: (orgId?: string) => ["handoff", orgId] as const,
  leads: (orgId?: string, params?: ListLeadsParams) => ["leads", orgId, params ?? {}] as const,
};

/* ── Agents ────────────────────────────────────────────────────────── */

/** Fields the backend returns on config that the older frontend type leaves out. */
export type AgentConfig = AgentConfigResponse & {
  primary_language?: string;
  supported_languages?: string[];
  welcome_message?: string | null;
  human_handoff_enabled?: boolean;
  max_call_duration_seconds?: number;
  custom_settings?: Record<string, unknown>;
};
export type Agent = Omit<AgentResponse, "config"> & { agent_type?: string; config?: AgentConfig | null };

export type AgentStatus = "published" | "draft" | "archived";
export const agentStatus = (a: Pick<Agent, "status">): AgentStatus =>
  a.status === "draft" || a.status === "archived" ? a.status : "published";

export function useAgents() {
  const orgId = useOrgId();
  return useQuery({
    queryKey: qk.agents(orgId),
    queryFn: () => agentsApi.listAgents(orgId!) as Promise<Agent[]>,
    enabled: !!orgId,
  });
}

export function usePublishAgent() {
  const orgId = useOrgId();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (agentId: string) => agentsApi.publishAgent(orgId!, agentId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: qk.agents(orgId) });
      qc.invalidateQueries({ queryKey: qk.didDirectory() });
    },
  });
}

export function useDeleteAgent() {
  const orgId = useOrgId();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (agentId: string) => agentsApi.deleteAgent(orgId!, agentId),
    onSuccess: () => qc.invalidateQueries({ queryKey: qk.agents(orgId) }),
  });
}

/** Outbound gates as the backend reports them (outbound stays blocked; this is read-only). */
export function useOutboundStatus() {
  const orgId = useOrgId();
  return useQuery({
    queryKey: ["outbound-status", orgId],
    queryFn: () => agentsApi.getOutboundStatus(orgId!),
    enabled: !!orgId,
  });
}

/** One voice from the backend's Sarvam bulbul:v3 catalog (GET /agents/voices). */
export interface CatalogVoice {
  id: string;
  name: string;
  gender: string;
  language: string;
  accent: string;
  tone: string;
  sample_text: string;
  tag?: string | null;
  recommended_for?: string;
  provider?: string;
  model?: string;
}

export function useVoiceCatalog() {
  const orgId = useOrgId();
  return useQuery({
    queryKey: ["voice-catalog", orgId],
    queryFn: () => agentsApi.listVoices(orgId!) as unknown as Promise<CatalogVoice[]>,
    enabled: !!orgId,
    staleTime: 10 * 60_000,
  });
}

/* ── Calls ─────────────────────────────────────────────────────────── */

export function useCalls(params: ListCallsParams = {}, opts: { refetchMs?: number } = {}) {
  const orgId = useOrgId();
  return useQuery({
    queryKey: qk.calls(orgId, params),
    queryFn: () => callsApi.listCalls(orgId!, params),
    enabled: !!orgId,
    refetchInterval: opts.refetchMs,
  });
}

export function useCall(callId?: string) {
  const orgId = useOrgId();
  return useQuery({
    queryKey: qk.call(orgId, callId),
    queryFn: () => callsApi.getCallDetails(orgId!, callId!),
    enabled: !!orgId && !!callId,
    // While the call is still going, keep the transcript coming in.
    refetchInterval: (q) => (q.state.data?.status === "in_progress" ? 4_000 : false),
  });
}

/* ── Credits + usage ───────────────────────────────────────────────── */

export function useCredits() {
  const orgId = useOrgId();
  return useQuery({
    queryKey: qk.credits(orgId),
    queryFn: () => creditsApi.summary(orgId!),
    enabled: !!orgId,
    refetchInterval: 60_000,
  });
}

export function useUsage(fromDate?: string, toDate?: string) {
  const orgId = useOrgId();
  return useQuery({
    queryKey: qk.usage(orgId, fromDate, toDate),
    queryFn: () => usageApi.getUsageSummary(orgId!, fromDate, toDate),
    enabled: !!orgId,
  });
}

/* ── Numbers (DID directory: plan + agent + voice per number) ─────── */

export function useDIDDirectory() {
  const { isAuthenticated } = useAuth();
  return useQuery({
    queryKey: qk.didDirectory(),
    queryFn: () => didDirectoryApi.list(),
    enabled: isAuthenticated,
  });
}

/** Numbers of the active org, from the one DID directory query. */
export function useNumbers() {
  const orgId = useOrgId();
  const q = useDIDDirectory();
  return { ...q, data: q.data?.numbers.filter((n) => n.organization_id === orgId) };
}

/* ── Knowledge, handoff, leads ─────────────────────────────────────── */

/** The backend's list endpoints return { data, meta }; screens read items/total. */
function paged<T>(res: PaginatedResponse<T>): PaginatedResponse<T> & { items: T[]; total: number } {
  const items = res.items ?? res.data ?? [];
  return { ...res, items, total: res.total ?? res.meta?.total ?? items.length };
}

export function useKnowledge() {
  const orgId = useOrgId();
  return useQuery({
    queryKey: qk.knowledge(orgId),
    queryFn: async () => paged(await knowledgeApi.listDocuments(orgId!, { pageSize: 100 })),
    enabled: !!orgId,
  });
}

export function useHandoff() {
  const orgId = useOrgId();
  return useQuery({
    queryKey: qk.handoff(orgId),
    queryFn: () => handoffApi.getConfig(orgId!),
    enabled: !!orgId,
  });
}

export function useLeads(params: ListLeadsParams = {}) {
  const orgId = useOrgId();
  return useQuery({
    queryKey: qk.leads(orgId, params),
    queryFn: async () => paged(await leadsApi.listLeads(orgId!, params)),
    enabled: !!orgId,
  });
}
