 "use client";
import Link from "next/link";
import {usePathname} from "next/navigation";
import {Bell,Menu,PanelLeft,Search} from "lucide-react";
import {useCredits,useOutboundStatus} from "@/lib/query/hooks";
import {OrgSwitcher} from "@/components/cw/shell/Shell";
import {DASHBOARD_SEARCH_INDEX} from "@/data/dashboardSearchIndex";
import {useAuth} from "@/context/AuthContext";
interface AppHeaderProps {
  onToggleMobileSidebar: () => void;
  onOpenSearch?: () => void;
  isCollapsed?: boolean;
  onToggleCollapse?: () => void;
  theme?: "dark" | "light";
  onToggleTheme?: () => void;
}


export default function AppHeader({onToggleMobileSidebar,onOpenSearch,onToggleCollapse}:AppHeaderProps){
 const path=usePathname(), credits=useCredits(), outbound=useOutboundStatus();
 const {user,organizations}=useAuth();
 const title=DASHBOARD_SEARCH_INDEX.find(item=>item.href===path)?.name || "Operations";
 return <header className="space-y-3">
 <div className="flex items-center gap-3 text-sm">
 <button aria-label="Toggle menu" className="lg:hidden" onClick={onToggleMobileSidebar}><Menu size={18}/></button>
 <button aria-label="Collapse navigation" className="hidden lg:block bg-white border border-black/10 rounded-full p-2" onClick={onToggleCollapse}><PanelLeft size={16}/></button>
 <strong className="mr-auto truncate text-lg">{title}</strong>
 {organizations.length>1 && <OrgSwitcher compact/>}
 <details className="relative"><summary className="list-none flex cursor-pointer gap-2 bg-white border border-black/10 rounded-full px-3 py-2 text-xs"><Bell size={14}/><span className="hidden sm:inline">Notifications</span></summary>
 <div className="absolute z-40 right-0 mt-2 rounded-xl shadow-lg bg-white p-4 text-xs space-y-3 w-56">
 <p>{credits.data ? credits.data.is_negative ? "Balance below zero. Review usage." : "Balance available." : "Balance unavailable"}</p>
 <Link href="/dashboard/campaigns">{outbound.data ? outbound.data.outbound_enabled && !outbound.data.outbound_kill_switch ? "Outbound calling is on" : "Outbound calling is off" : "Check outbound status"}</Link></div></details>
 <Link className="bg-emerald-100 rounded-full px-3 py-2 text-xs text-emerald-900 whitespace-nowrap" href="/dashboard/billing">{credits.data ? "₹"+credits.data.balance_rupees.toLocaleString("en-IN") : "—"} credits</Link>
 <Link className="bg-purple-200 rounded-full size-8 grid place-items-center" title="Team" href="/dashboard/team">{(user?.full_name||user?.email||"").slice(0,1).toUpperCase()}</Link>
 </div>
 <button onClick={onOpenSearch} className="w-full rounded-full flex items-center gap-3 bg-white/90 border border-black/10 shadow-sm px-5 py-4 text-sm text-slate-600"><Search size={17} className="text-orange-500"/>Search dashboard…<kbd className="ml-auto text-xs">Ctrl K</kbd></button>
 </header>
}