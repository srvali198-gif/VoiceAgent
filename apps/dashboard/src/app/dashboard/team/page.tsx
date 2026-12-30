"use client";

import React, { useState, useEffect, useCallback } from "react";
import Link from "next/link";
import {
  Users,
  UserPlus,
  ShieldCheck,
  Mail,
  CheckCircle2,
  Clock,
  X,
  Trash2,
  Copy,
  AlertCircle,
  Loader2,
  RefreshCw,
} from "lucide-react";
import WorkspaceCard from "@/components/dashboard/WorkspaceCard";
import { useAuth } from "@/context/AuthContext";
import { organizationsApi } from "@/lib/api/platformorganizationsApi";
import {
  OrganizationInvitationResponse,
  OrganizationMemberResponse,
  OrgRole,
} from "@/types/platform";

const ASSIGNABLE_ROLES: Array<{ value: "admin" | "manager" | "counselor" | "staff" | "viewer"; label: string }> = [
  { value: "admin", label: "Admin" },
  { value: "manager", label: "Manager" },
  { value: "counselor", label: "Counselor" },
  { value: "staff", label: "Staff" },
  { value: "viewer", label: "Viewer" },
];

export default function TeamPage() {
  const { activeOrg, user } = useAuth();
  const orgId = activeOrg?.organization_id || activeOrg?.id;
  const currentUserRole = (activeOrg?.role || "viewer").toLowerCase();
  const canManageTeam = false; // This API release supports membership reads only.

  const [members, setMembers] = useState<OrganizationMemberResponse[]>([]);
  const [invitations, setInvitations] = useState<OrganizationInvitationResponse[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [noticeMessage, setNoticeMessage] = useState<string | null>(null);

  // Invite modal state
  const [inviteModalOpen, setInviteModalOpen] = useState(false);
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<"admin" | "manager" | "counselor" | "staff" | "viewer">("staff");
  const [isInviting, setIsInviting] = useState(false);
  const [lastCreatedInviteLink, setLastCreatedInviteLink] = useState<string | null>(null);

  const showNotice = (msg: string) => {
    setNoticeMessage(msg);
    setTimeout(() => setNoticeMessage(null), 5000);
  };

  const loadTeamData = useCallback(async () => {
    if (!orgId) return;
    setIsLoading(true);
    setErrorMessage(null);
    try {
      const [memberList, inviteList] = await Promise.all([
        organizationsApi.listMembers(orgId),
        canManageTeam ? organizationsApi.listInvitations(orgId).catch(() => []) : Promise.resolve([]),
      ]);
      setMembers(memberList);
      setInvitations(inviteList);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : (err as { message?: string })?.message || "Failed to load organization team.";
      setErrorMessage(msg);
    } finally {
      setIsLoading(false);
    }
  }, [orgId, canManageTeam]);

  useEffect(() => {
    void loadTeamData();
  }, [loadTeamData]);

  const handleInvite = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!orgId || !inviteEmail.trim()) return;
    setErrorMessage(null);
    setIsInviting(true);
    try {
      const created = await organizationsApi.inviteMember(orgId, {
        email: inviteEmail.trim().toLowerCase(),
        role: inviteRole,
      });
      const origin = typeof window !== "undefined" ? window.location.origin : "";
      const link = created.token ? `${origin}/invite/${created.token}` : null;
      setLastCreatedInviteLink(link);
      setInviteEmail("");
      setInviteModalOpen(false);
      showNotice(`Invitation created for ${created.email} (${created.role}).`);
      await loadTeamData();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : (err as { message?: string })?.message || "Failed to send invitation.";
      setErrorMessage(msg);
    } finally {
      setIsInviting(false);
    }
  };

  const handleRoleChange = async (member: OrganizationMemberResponse, nextRole: OrgRole) => {
    if (!orgId || nextRole === member.role) return;
    setErrorMessage(null);
    try {
      await organizationsApi.updateMemberRole(orgId, member.id, nextRole);
      showNotice(`Updated ${member.full_name || member.email || "member"} role to ${nextRole}.`);
      await loadTeamData();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : (err as { message?: string })?.message || "Role update rejected by backend policy.";
      setErrorMessage(msg);
    }
  };

  const handleRemoveMember = async (member: OrganizationMemberResponse) => {
    if (!orgId) return;
    if (!confirm(`Remove ${member.full_name || member.email || "this member"} from the organization?`)) {
      return;
    }
    setErrorMessage(null);
    try {
      await organizationsApi.removeMember(orgId, member.id);
      showNotice(`Removed ${member.full_name || member.email || "member"} from organization.`);
      await loadTeamData();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : (err as { message?: string })?.message || "Could not remove member.";
      setErrorMessage(msg);
    }
  };

  const handleRevokeInvitation = async (inv: OrganizationInvitationResponse) => {
    if (!orgId) return;
    setErrorMessage(null);
    try {
      await organizationsApi.revokeInvitation(orgId, inv.id);
      showNotice(`Revoked invitation for ${inv.email}.`);
      await loadTeamData();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : (err as { message?: string })?.message || "Failed to revoke invitation.";
      setErrorMessage(msg);
    }
  };

  const pendingInvitations = invitations.filter((i) => i.status === "pending");

  return (
    <div className="space-y-6 font-sans text-[#1A1A1A]">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-4 pb-4 border-b border-black/[0.06]">
        <div>
          <div className="flex items-center gap-2">
            <Link href="/dashboard" className="text-xs font-semibold text-black/50 hover:text-[#1A1A1A]">
              Overview
            </Link>
            <span className="text-black/20">/</span>
            <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-[#1A1A1A] bg-[#FFD9A0] px-3 py-0.5 rounded-full">
              Team &amp; Access
            </span>
          </div>

          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[#1A1A1A] mt-2">
            Organization Members &amp; Invitations
          </h1>
          <p className="text-sm text-black/60 mt-1 max-w-2xl leading-relaxed">
            Manage members, enforce backend RBAC roles (Owner, Admin, Manager, Counselor, Staff, Viewer), and track pending staff invitations.
          </p>
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          <button
            type="button"
            onClick={() => void loadTeamData()}
            className="inline-flex items-center gap-2 bg-[#FBF7ED] hover:bg-[#FAF3E4] text-[#1A1A1A] text-xs font-semibold px-4 py-2.5 rounded-full border border-black/[0.06] cursor-pointer"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>

          {canManageTeam && (
            <button
              type="button"
              onClick={() => setInviteModalOpen(true)}
              className="inline-flex items-center gap-2 bg-[#111111] hover:bg-black text-white text-xs font-semibold px-5 py-2.5 rounded-full transition-colors cursor-pointer shadow-sm"
            >
              <UserPlus className="w-3.5 h-3.5 text-white" />
              <span>Invite Staff Member</span>
            </button>
          )}
        </div>
      </div>

      {errorMessage && (
        <div className="p-3.5 rounded-2xl bg-rose-50 border border-rose-200 flex items-center justify-between text-xs text-rose-800">
          <div className="flex items-center gap-2.5">
            <AlertCircle className="w-4 h-4 text-rose-600 shrink-0" />
            <span>{errorMessage}</span>
          </div>
          <button onClick={() => setErrorMessage(null)} className="underline text-[11px] cursor-pointer">
            Dismiss
          </button>
        </div>
      )}

      {noticeMessage && (
        <div className="bg-[#C1F2D5]/50 border border-[#16856B]/20 p-3.5 rounded-2xl flex items-center justify-between gap-3 text-xs text-[#16856B]">
          <div className="flex items-center gap-2.5">
            <CheckCircle2 className="w-4 h-4 shrink-0" />
            <span>{noticeMessage}</span>
          </div>
          {lastCreatedInviteLink && (
            <button
              type="button"
              onClick={() => {
                navigator.clipboard?.writeText(lastCreatedInviteLink);
                showNotice("Invite link copied to clipboard.");
              }}
              className="inline-flex items-center gap-1 px-3 py-1 rounded-full bg-white text-[#16856B] font-semibold border border-[#16856B]/30 cursor-pointer"
            >
              <Copy className="w-3 h-3" />
              <span>Copy Invite Link</span>
            </button>
          )}
        </div>
      )}

      {/* Summary Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <WorkspaceCard
          name="Active Members"
          icon={Users}
          description="Verified users belonging to this organization."
          metric={`${members.length} members`}
          metricLabel={`Your role: ${currentUserRole}`}
          status="Synced"
          statusType="ready"
          actionLabel="Active directory"
        />
        <WorkspaceCard
          name="Pending Invitations"
          icon={Mail}
          description="Invitations awaiting acceptance via secure token."
          metric={`${pendingInvitations.length} pending`}
          metricLabel="7-day expiration window"
          status={pendingInvitations.length > 0 ? "Pending" : "Clear"}
          statusType={pendingInvitations.length > 0 ? "live" : "ready"}
          actionLabel="Invitation ledger"
        />
        <WorkspaceCard
          name="RBAC Enforcement"
          icon={ShieldCheck}
          description="Server-side role verification & audit trail enabled."
          metric="Strict Mode"
          metricLabel="Anti-escalation enforced"
          status="Protected"
          statusType="ready"
          actionLabel="Tenant isolated"
        />
      </div>

      {/* Members Table */}
      <div className="bg-white rounded-[26px] border border-black/[0.06] overflow-hidden shadow-2xs">
        <div className="flex items-center justify-between px-6 py-4 bg-white border-b border-black/[0.06]">
          <div className="flex items-center gap-2.5">
            <span className="text-xs font-bold text-[#1A1A1A]">Organization Members</span>
            <span className="text-xs text-black/50">({members.length})</span>
          </div>
          <span className="text-xs text-black/50">{activeOrg?.organization_name || "Workspace"}</span>
        </div>

        <div className="overflow-x-auto">
          {isLoading ? (
            <div className="py-12 flex items-center justify-center gap-2 text-xs text-slate-500">
              <Loader2 className="w-4 h-4 animate-spin" />
              <span>Loading organization members...</span>
            </div>
          ) : members.length === 0 ? (
            <div className="py-12 text-center text-xs text-slate-500">
              No organization members found.
            </div>
          ) : (
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="bg-[#FBF7ED] border-b border-black/[0.06] text-black/45 font-semibold text-[11px]">
                  <th className="py-3.5 px-6">Member</th>
                  <th className="py-3.5 px-4">Role</th>
                  <th className="py-3.5 px-4">Status</th>
                  <th className="py-3.5 px-4">Joined</th>
                  <th className="py-3.5 px-6 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-black/[0.06]">
                {members.map((member) => {
                  const isSelf = member.user_id === user?.id;
                  const isOwner = member.role.toLowerCase() === "owner";
                  const canEditThisMember =
                    canManageTeam && !isSelf && (currentUserRole === "owner" || !isOwner);

                  return (
                    <tr key={member.id} className="hover:bg-[#FBF7ED]/50 transition-colors">
                      <td className="py-4 px-6">
                        <div className="font-bold text-[#1A1A1A]">
                          {member.full_name || member.email || member.user_id}
                          {isSelf && (
                            <span className="ml-2 text-[10px] font-semibold px-2 py-0.5 rounded-full bg-slate-100 text-slate-600">
                              You
                            </span>
                          )}
                        </div>
                        <div className="text-[11px] text-black/50 mt-0.5">{member.email || "—"}</div>
                      </td>

                      <td className="py-4 px-4 whitespace-nowrap">
                        {canEditThisMember ? (
                          <select
                            value={member.role}
                            onChange={(e) => void handleRoleChange(member, e.target.value)}
                            className="text-xs font-semibold px-3 py-1 rounded-full bg-[#FBF7ED] border border-black/[0.1] cursor-pointer"
                          >
                            {currentUserRole === "owner" && <option value="owner">Owner</option>}
                            {ASSIGNABLE_ROLES.map((r) => (
                              <option key={r.value} value={r.value}>
                                {r.label}
                              </option>
                            ))}
                          </select>
                        ) : (
                          <span className="inline-flex items-center px-3 py-1 rounded-full text-[11px] font-semibold bg-[#BCD0F5]/50 text-blue-950 capitalize">
                            {member.role}
                          </span>
                        )}
                      </td>

                      <td className="py-4 px-4 whitespace-nowrap">
                        <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold bg-[#C1F2D5] text-[#16856B] px-3 py-0.5 rounded-full">
                          <span className="w-1.5 h-1.5 rounded-full bg-[#16856B]" />
                          {member.is_active ? "Active" : "Inactive"}
                        </span>
                      </td>

                      <td className="py-4 px-4 text-black/50 text-xs">
                        {new Date(member.joined_at).toLocaleDateString()}
                      </td>

                      <td className="py-4 px-6 text-right whitespace-nowrap">
                        {canEditThisMember ? (
                          <button
                            type="button"
                            onClick={() => void handleRemoveMember(member)}
                            className="inline-flex items-center gap-1 px-3 py-1.5 rounded-full text-xs font-semibold text-rose-700 bg-rose-50 hover:bg-rose-100 border border-rose-200 cursor-pointer"
                          >
                            <Trash2 className="w-3 h-3" />
                            <span>Remove</span>
                          </button>
                        ) : (
                          <span className="text-[11px] text-black/35">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </div>
      </div>

      {/* Invitations Table */}
      {canManageTeam && (
        <div className="bg-white rounded-[26px] border border-black/[0.06] overflow-hidden shadow-2xs">
          <div className="flex items-center justify-between px-6 py-4 bg-white border-b border-black/[0.06]">
            <span className="text-xs font-bold text-[#1A1A1A]">
              Staff Invitations ({invitations.length})
            </span>
          </div>

          <div className="overflow-x-auto">
            {invitations.length === 0 ? (
              <div className="py-8 text-center text-xs text-slate-500">
                No invitations sent yet. Click &ldquo;Invite Staff Member&rdquo; to add teammates.
              </div>
            ) : (
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="bg-[#FBF7ED] border-b border-black/[0.06] text-black/45 font-semibold text-[11px]">
                    <th className="py-3 px-6">Invited Email</th>
                    <th className="py-3 px-4">Role</th>
                    <th className="py-3 px-4">Status</th>
                    <th className="py-3 px-4">Expires</th>
                    <th className="py-3 px-6 text-right">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-black/[0.06]">
                  {invitations.map((inv) => (
                    <tr key={inv.id} className="hover:bg-[#FBF7ED]/50">
                      <td className="py-3.5 px-6 font-semibold">{inv.email}</td>
                      <td className="py-3.5 px-4 capitalize">{inv.role}</td>
                      <td className="py-3.5 px-4">
                        <span
                          className={`inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-semibold capitalize ${
                            inv.status === "pending"
                              ? "bg-[#FFD9A0] text-amber-950"
                              : inv.status === "accepted"
                              ? "bg-[#C1F2D5] text-[#16856B]"
                              : "bg-slate-100 text-slate-600"
                          }`}
                        >
                          {inv.status === "pending" && <Clock className="w-3 h-3" />}
                          {inv.status}
                        </span>
                      </td>
                      <td className="py-3.5 px-4 text-black/50">
                        {new Date(inv.expires_at).toLocaleDateString()}
                      </td>
                      <td className="py-3.5 px-6 text-right space-x-2">
                        {inv.status === "pending" && (
                          <button
                            type="button"
                            onClick={() => void handleRevokeInvitation(inv)}
                            className="px-3 py-1 rounded-full text-xs font-semibold text-rose-700 bg-rose-50 hover:bg-rose-100 border border-rose-200 cursor-pointer"
                          >
                            Revoke
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}

      {/* Invite Modal */}
      {inviteModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/25 backdrop-blur-xs">
          <div className="bg-white rounded-[28px] border border-black/[0.08] shadow-xl max-w-md w-full p-6 sm:p-7">
            <div className="pb-4 border-b border-black/[0.06] flex items-center justify-between">
              <div>
                <span className="text-[10px] font-bold uppercase tracking-wider text-black/40">
                  STAFF INVITATION
                </span>
                <h3 className="text-base font-bold text-[#1A1A1A]">Invite Staff Member</h3>
              </div>
              <button
                type="button"
                onClick={() => setInviteModalOpen(false)}
                className="p-2 rounded-full text-black/40 hover:text-[#1A1A1A] hover:bg-[#FBF7ED] cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <form onSubmit={handleInvite} className="my-5 space-y-4">
              <div>
                <label className="text-xs font-semibold block mb-1.5">Staff Email Address</label>
                <input
                  type="email"
                  required
                  value={inviteEmail}
                  onChange={(e) => setInviteEmail(e.target.value)}
                  placeholder="teammate@organization.com"
                  className="w-full text-xs px-4 py-2.5 bg-[#FBF7ED] border border-black/[0.08] rounded-xl focus:outline-none focus:ring-2 focus:ring-black/20"
                />
              </div>

              <div>
                <label className="text-xs font-semibold block mb-1.5">Assigned Role</label>
                <select
                  value={inviteRole}
                  onChange={(e) =>
                    setInviteRole(
                      e.target.value as "admin" | "manager" | "counselor" | "staff" | "viewer"
                    )
                  }
                  className="w-full text-xs px-4 py-2.5 bg-[#FBF7ED] border border-black/[0.08] rounded-xl"
                >
                  {ASSIGNABLE_ROLES.map((r) => (
                    <option key={r.value} value={r.value}>
                      {r.label}
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex justify-end gap-2 pt-2">
                <button
                  type="button"
                  onClick={() => setInviteModalOpen(false)}
                  className="px-4 py-2 rounded-full text-xs font-semibold text-black/60 hover:bg-slate-100 cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={isInviting}
                  className="px-5 py-2 rounded-full text-xs font-semibold bg-[#111111] hover:bg-black text-white cursor-pointer disabled:opacity-60"
                >
                  {isInviting ? "Sending..." : "Create Invitation"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
