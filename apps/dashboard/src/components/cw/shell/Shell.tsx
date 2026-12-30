"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import {
  BookOpen,
  Bot,
  Building2,
  Calendar,
  ChevronsUpDown,
  CreditCard,
  Hash,
  History,
  LayoutGrid,
  LogOut,
  Menu,
  MessageSquare,
  Moon,
  PhoneOutgoing,
  Plus,
  Radio,
  Search,
  Settings,
  Sun,
  UserCheck,
  BarChart3,
  Bell,
  Check,
  X,
  Compass,
  Coins,
  PanelLeft,
  BookOpenText,
  type LucideIcon,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { usePalette } from "@/context/PaletteContext";
import { useAuth } from "@/context/AuthContext";
import { useCalls, useCredits, useOrg } from "@/lib/query/hooks";
import { Badge, Button, Skeleton, Tooltip } from "@/components/cw/ui";
import { Tour, startTour } from "@/components/cw/domain/Tour";
import { AssistantDock } from "@/components/cw/domain/AssistantDock";

/* ── Navigation (task-based groups) ────────────────────────────────── */

interface NavItem {
  label: string;
  href: string;
  icon: LucideIcon;
  exact?: boolean;
  /** Shown as a small grey tag; outbound stays blocked server-side. */
  tag?: string;
}

export const NAV_GROUPS: { title: string; items: NavItem[] }[] = [
  {
    title: "Your Agents",
    items: [
      { label: "Overview", href: "/dashboard", icon: LayoutGrid, exact: true },
      { label: "AI Agents", href: "/dashboard/agents", icon: Bot },
      { label: "Hire an agent", href: "/dashboard?hire=1", icon: Plus },
      { label: "Knowledge Base", href: "/dashboard/knowledge", icon: BookOpen },
    ],
  },
  {
    title: "Results",
    items: [
      { label: "Live Calling", href: "/dashboard/calls", icon: Radio },
      { label: "Call History", href: "/dashboard/call-history", icon: History },
      { label: "Analytics & Leads", href: "/dashboard/analytics", icon: BarChart3 },
    ],
  },
  {
    title: "Calling",
    items: [
      { label: "Phone Numbers", href: "/dashboard/numbers", icon: Hash },
      { label: "Counselor Handoff", href: "/dashboard/settings/human-handoff", icon: UserCheck },
      { label: "Calling Lists", href: "/dashboard/outbound-scheduler", icon: PhoneOutgoing, tag: "Blocked" },
      { label: "Callbacks", href: "/dashboard/callbacks", icon: Calendar },
      { label: "WhatsApp", href: "/dashboard/whatsapp", icon: MessageSquare },
    ],
  },
  {
    title: "Workspace",
    items: [
      { label: "Usage & Credits", href: "/dashboard/billing", icon: CreditCard },
      { label: "Settings", href: "/dashboard/settings", icon: Settings },
    ],
  },
];

function isActive(pathname: string, item: NavItem) {
  if (item.href.includes("?")) return false;
  if (item.exact) return pathname === item.href || pathname === `${item.href}/`;
  return pathname === item.href || pathname.startsWith(`${item.href}/`);
}

/* ── Org switcher (same AuthContext.switchOrganization as PR 38) ──── */

export function OrgSwitcher({ compact = false }: { compact?: boolean }) {
  const { orgId, orgName, organizations, switchOrganization } = useOrg();
  const many = (organizations?.length ?? 0) > 1;
  const trigger = (
    <button
      type="button"
      disabled={!many}
      aria-label={`Organization: ${orgName ?? "none"}${many ? ", change" : ""}`}
      className={cn(
        "flex w-full items-center gap-2 rounded-cw border border-cw-border bg-cw-surface px-2.5 py-2 text-left text-sm text-cw-text",
        many && "hover:bg-cw-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]",
        compact && "py-1.5"
      )}
    >
      <Building2 className="h-4 w-4 shrink-0 text-cw-muted" aria-hidden />
      <span className="min-w-0 flex-1 truncate font-medium">{orgName ?? "No organization"}</span>
      {many && <ChevronsUpDown className="h-3.5 w-3.5 shrink-0 text-cw-subtle" aria-hidden />}
    </button>
  );
  if (!many) return trigger;
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>{trigger}</DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content
          align="start"
          sideOffset={6}
          className="cw-root z-50 min-w-[220px] rounded-cw border border-cw-border bg-cw-surface p-1 text-cw-text shadow-cw-lg"
        >
          <DropdownMenu.Label className="px-2 py-1.5 text-xs text-cw-muted">
            Agents, calls and credits below follow this organization
          </DropdownMenu.Label>
          {organizations.map((o) => (
            <DropdownMenu.Item
              key={o.organization_id}
              onSelect={() => o.organization_id !== orgId && switchOrganization(o.organization_id)}
              className="flex cursor-pointer items-center gap-2 rounded-cw-sm px-2 py-1.5 text-sm outline-none data-[highlighted]:bg-cw-surface-2"
            >
              <span className="w-4">{o.organization_id === orgId && <Check className="h-3.5 w-3.5" aria-hidden />}</span>
              <span className="flex-1 truncate">{o.organization_name}</span>
              <span className="text-xs capitalize text-cw-subtle">{o.role}</span>
            </DropdownMenu.Item>
          ))}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}


/* ── Credits card (bottom of sidebar, from creditsApi.summary) ────── */

function minutesRange(minutes: number) {
  const m = Math.max(0, Math.floor(minutes));
  if (m < 2) return `${m} min of calls`;
  // Real minutes from balance ÷ rate; shown as a short range because call length varies.
  const lo = Math.max(1, Math.floor(m * 0.85));
  return lo === m ? `${m} min of calls` : `${lo}–${m} min of calls`;
}

export function CreditsCard({ onNavigate }: { onNavigate?: () => void }) {
  const { data, isLoading, isError, refetch } = useCredits();
  return (
    <div className="rounded-cw-lg border border-cw-border bg-cw-surface p-3">
      <div className="flex items-center justify-between">
        <p className="text-[11px] font-semibold uppercase tracking-wide text-cw-subtle">Credits</p>
        <Coins className="h-3.5 w-3.5 text-cw-warning" aria-hidden />
      </div>
      {isLoading ? (
        <Skeleton className="mt-2 h-7 w-20" />
      ) : isError || !data ? (
        <button onClick={() => refetch()} className="mt-2 text-xs text-cw-muted underline">
          Couldn&apos;t load. Try again
        </button>
      ) : (
        <>
          <p
            className={cn(
              "mt-1 text-2xl font-semibold tabular-nums",
              data.is_negative || data.is_blocked ? "text-cw-danger" : data.is_low ? "text-cw-warning" : "text-cw-text"
            )}
          >
            ₹{data.balance_rupees.toLocaleString("en-IN", { maximumFractionDigits: 0 })}
          </p>
          <p className="text-xs text-cw-muted">
            {data.is_negative ? "Below zero: calls may stop" : minutesRange(data.minutes_left)}
          </p>
        </>
      )}
      <Button asChild variant="secondary" size="sm" className="mt-2 w-full">
        <Link href="/dashboard/billing" onClick={onNavigate}>
          <Plus aria-hidden /> Add credits
        </Link>
      </Button>
      {data && !data.online_payments_enabled && (
        <p className="mt-1.5 text-[11px] text-cw-subtle">Online payment coming soon. Top-ups are added by our team for now.</p>
      )}
    </div>
  );
}

/* ── Sidebar ───────────────────────────────────────────────────────── */

export function Sidebar({
  mobileOpen,
  onCloseMobile,
  onOpenSearch,
}: {
  mobileOpen: boolean;
  onCloseMobile: () => void;
  onOpenSearch: () => void;
}) {
  const pathname = usePathname() || "/dashboard";
  return (
    <>
      {mobileOpen && <div className="fixed inset-0 z-30 bg-cw-overlay lg:hidden" onClick={onCloseMobile} aria-hidden />}
      <aside
        aria-label="Main navigation"
        className={cn(
          "fixed inset-y-0 left-0 z-40 flex w-[var(--cw-sidebar-w)] flex-col border-r border-cw-border bg-cw-bg transition-transform lg:translate-x-0",
          mobileOpen ? "translate-x-0" : "-translate-x-full"
        )}
      >
        <div className="flex h-[var(--cw-header-h)] items-center gap-2 px-4">
          <Link href="/dashboard" className="flex items-center gap-2" onClick={onCloseMobile}>
            <span className="flex h-7 w-7 items-center justify-center rounded-cw-sm bg-cw-brand text-sm font-bold text-white">C</span>
            <span className="text-[17px] font-semibold tracking-tight text-cw-text">Callwise</span>
          </Link>
          <button className="ml-auto rounded-cw-sm p-1 text-cw-muted lg:hidden" onClick={onCloseMobile} aria-label="Close menu">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="space-y-2 px-3 pb-3">
          <AccountBlock />
          <button
            type="button"
            onClick={onOpenSearch}
            className="flex h-8 w-full items-center gap-2 rounded-cw-sm px-2 text-sm text-cw-muted hover:bg-cw-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]"
          >
            <Search className="h-4 w-4" aria-hidden />
            <span className="flex-1 text-left">Search</span>
            <kbd className="rounded border border-cw-border px-1.5 text-[10px] text-cw-subtle">Ctrl K</kbd>
          </button>
        </div>

        <nav className="flex-1 overflow-y-auto px-3 pb-3">
          {NAV_GROUPS.map((g) => (
            <div key={g.title} className="mb-3">
              <p className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-cw-subtle">{g.title}</p>
              <ul className="space-y-0.5">
                {g.items.map((item) => {
                  const active = isActive(pathname, item);
                  const Icon = item.icon;
                  return (
                    <li key={item.href}>
                      <Link
                        href={item.href}
                        onClick={onCloseMobile}
                        aria-current={active ? "page" : undefined}
                        className={cn(
                          "flex items-center gap-2.5 rounded-cw-sm px-2 py-[5px] text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]",
                          active
                            ? "border border-cw-border bg-cw-surface font-medium text-cw-text shadow-cw"
                            : "border border-transparent text-cw-muted hover:bg-cw-surface-2 hover:text-cw-text"
                        )}
                      >
                        <Icon className="h-4 w-4 shrink-0" aria-hidden />
                        <span className="flex-1 truncate">{item.label}</span>
                        {item.tag && <span className="text-[10px] font-medium uppercase text-cw-subtle">{item.tag}</span>}
                      </Link>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </nav>

        <div className="space-y-1.5 border-t border-cw-border p-3">
          <CreditsCard onNavigate={onCloseMobile} />
        </div>
      </aside>
    </>
  );
}

/** Account block: organization (switcher) + who is signed in. */
function AccountBlock() {
  const { user } = useOrg();
  return (
    <div className="space-y-1">
      <OrgSwitcher />
      {user?.email && <p className="truncate px-2 text-[11px] text-cw-subtle">Signed in as {user.email}</p>}
    </div>
  );
}

/* ── CreditsChip (green / amber / red from creditsApi.summary) ─────── */

export function CreditsChip() {
  const { data, isLoading, isError } = useCredits();
  if (isLoading) return <Skeleton className="h-7 w-24" />;
  if (isError || !data) return null;
  const tone = data.is_negative || data.is_blocked ? "danger" : data.is_low ? "warning" : "success";
  const label = `₹${data.balance_rupees.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
  const helper =
    tone === "danger"
      ? "Balance is below zero. Top up so calls keep connecting."
      : tone === "warning"
        ? `Running low: about ${Math.floor(data.minutes_left)} minutes left.`
        : `About ${Math.floor(data.minutes_left)} minutes of calls left on the ${data.plan} plan.`;
  return (
    <Tooltip content={helper}>
      <Link href="/dashboard/billing" aria-label={`Credits ${label}. ${helper}`}>
        <Badge tone={tone} dot className="h-7 px-2.5 text-[13px]">
          {label}
        </Badge>
      </Link>
    </Tooltip>
  );
}

/* ── Live status: calls in progress right now + the plan's per-minute rate ── */

function LiveStatus() {
  const onCall = useCalls({ page: 1, pageSize: 1, status: "in_progress" }, { refetchMs: 10_000 });
  const credits = useCredits();
  // The backend filters by status; guard on the first row too so an unfiltered list never shows as "on call".
  const first = onCall.data?.items?.[0];
  const n = first && first.status === "in_progress" ? onCall.data?.total ?? 0 : 0;
  const rate = credits.data?.rate_rupees;
  return (
    <Tooltip content="Calls being answered right now, and what a minute costs on your plan.">
      <span className="hidden items-center gap-1.5 rounded-full border border-cw-border bg-cw-surface px-2.5 py-1 text-xs text-cw-muted md:inline-flex">
        <span className={cn("h-1.5 w-1.5 rounded-full", n > 0 ? "bg-cw-success" : "bg-cw-subtle")} aria-hidden />
        {onCall.isLoading ? "…" : `${n} on call${n === 1 ? "" : "s"}`}
        {typeof rate === "number" && <span className="text-cw-subtle">· ₹{rate.toFixed(1)}/min</span>}
      </span>
    </Tooltip>
  );
}

/* ── TopHeader ─────────────────────────────────────────────────────── */

export function TopHeader({ onOpenMenu }: { onOpenMenu: () => void }) {
  const { user, orgName } = useOrg();
  const { mode, toggleMode } = usePalette();
  const { logout } = useAuth();
  const name = user?.full_name || user?.email?.split("@")[0] || "Account";

  return (
    <header className="sticky top-0 z-20 flex h-[var(--cw-header-h)] items-center gap-2 border-b border-cw-border bg-cw-surface/90 px-4 backdrop-blur lg:px-6">
      <Button variant="ghost" size="icon" className="lg:hidden" onClick={onOpenMenu} aria-label="Open menu">
        <Menu />
      </Button>
      <PanelLeft className="hidden h-4 w-4 text-cw-subtle lg:block" aria-hidden />
      <span className="truncate text-sm text-cw-muted">{orgName ?? ""}</span>

      <div className="ml-auto flex items-center gap-1">
        <LiveStatus />
        <Button variant="ghost" size="sm" onClick={() => startTour()} className="hidden sm:inline-flex">
          <Compass aria-hidden /> Take the tour
        </Button>
        <Tooltip content="Help docs are coming soon">
          <Button variant="ghost" size="icon" aria-label="Help docs (coming soon)" aria-disabled>
            <BookOpenText />
          </Button>
        </Tooltip>
        <Button variant="ghost" size="icon" onClick={toggleMode} aria-label={mode === "dark" ? "Switch to light mode" : "Switch to dark mode"}>
          {mode === "dark" ? <Sun /> : <Moon />}
        </Button>
        <Tooltip content="Notifications are coming soon">
          <Button variant="ghost" size="icon" aria-label="Notifications (coming soon)" aria-disabled>
            <Bell />
          </Button>
        </Tooltip>
        <CreditsChip />
        <DropdownMenu.Root>
          <DropdownMenu.Trigger asChild>
            <button
              aria-label="Account menu"
              className="ml-1 flex h-8 w-8 items-center justify-center rounded-full bg-cw-brand-soft text-xs font-semibold uppercase text-cw-brand focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)]"
            >
              {name.slice(0, 1)}
            </button>
          </DropdownMenu.Trigger>
          <DropdownMenu.Portal>
            <DropdownMenu.Content
              align="end"
              sideOffset={6}
              className="cw-root z-50 min-w-[200px] rounded-cw border border-cw-border bg-cw-surface p-1 text-cw-text shadow-cw-lg"
            >
              <div className="px-2 py-1.5">
                <p className="text-sm font-medium">{name}</p>
                {user?.email && <p className="truncate text-xs text-cw-muted">{user.email}</p>}
              </div>
              <DropdownMenu.Separator className="my-1 h-px bg-cw-border" />
              <DropdownMenu.Item asChild className="flex cursor-pointer items-center gap-2 rounded-cw-sm px-2 py-1.5 text-sm outline-none data-[highlighted]:bg-cw-surface-2">
                <Link href="/dashboard/settings">
                  <Settings className="h-4 w-4" aria-hidden /> Settings
                </Link>
              </DropdownMenu.Item>
              <DropdownMenu.Item
                onSelect={logout}
                className="flex cursor-pointer items-center gap-2 rounded-cw-sm px-2 py-1.5 text-sm text-cw-danger outline-none data-[highlighted]:bg-cw-surface-2"
              >
                <LogOut className="h-4 w-4" aria-hidden /> Sign out
              </DropdownMenu.Item>
            </DropdownMenu.Content>
          </DropdownMenu.Portal>
        </DropdownMenu.Root>
      </div>
    </header>
  );
}

/* ── PageHeader (title + one-line helper + actions) ────────────────── */

export function PageHeader({
  title,
  helper,
  actions,
  badge,
}: {
  title: string;
  helper: string;
  actions?: React.ReactNode;
  badge?: React.ReactNode;
}) {
  return (
    <div className="mb-5 border-b border-black/10 pb-4 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <h1 className="text-2xl font-bold tracking-tight text-cw-text">{title}</h1>
          {badge}
        </div>
        <p className="mt-1 text-sm text-cw-muted">{helper}</p>
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}

/* ── AppShell ──────────────────────────────────────────────────────── */

export function AppShell({ children, onOpenSearch }: { children: React.ReactNode; onOpenSearch: () => void }) {
  const [mobileOpen, setMobileOpen] = React.useState(false);
  return (
    <div className="cw-root min-h-screen bg-cw-bg font-sans text-cw-text antialiased">
      <a href="#cw-main" className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-50 focus:rounded-cw focus:bg-cw-surface focus:p-2">
        Skip to content
      </a>
      <Sidebar mobileOpen={mobileOpen} onCloseMobile={() => setMobileOpen(false)} onOpenSearch={onOpenSearch} />
      <div className="lg:py-2 lg:pl-[var(--cw-sidebar-w)] lg:pr-2">
        <div className="min-h-[calc(100vh-16px)] overflow-hidden bg-cw-surface lg:rounded-cw-lg lg:border lg:border-cw-border">
          <TopHeader onOpenMenu={() => setMobileOpen(true)} />
          <main id="cw-main" className="mx-auto w-full max-w-[1200px] px-4 py-8 lg:px-10">
            {children}
          </main>
        </div>
      </div>
      <Tour />
      <AssistantDock />
    </div>
  );
}
