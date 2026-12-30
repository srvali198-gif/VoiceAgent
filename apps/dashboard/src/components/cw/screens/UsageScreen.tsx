"use client";

import * as React from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, CheckCircle2, Clock, IndianRupee, Plus, ReceiptText, ShieldCheck, Wallet } from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import { Badge, Button, Card, CardBody, CardHeader, DataTable, Dialog, EmptyState, ErrorState, Field, Input, Select, Skeleton, Stat, Switch, toast, type BadgeTone, type Column } from "@/components/cw/ui";
import { PlanBadge, formatWhen } from "@/components/cw/domain/badges";
import { creditsApi, type CreditAlerts, type CreditTransaction, type CreditsSummary } from "@/lib/api/creditsApi";
import { qk, useCredits, useOrgId } from "@/lib/query/hooks";

const inr = (n?: number | null) => `₹${(n ?? 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
const PACKS = [500, 1000, 2500, 5000];

// Razorpay Checkout, loaded only when someone pays (same flow as the earlier Credits panel).
interface RazorpaySuccess { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string }
interface RazorpayInstance { open: () => void; on: (ev: string, cb: (r: { error?: { description?: string } }) => void) => void }
type RazorpayCtor = new (options: Record<string, unknown>) => RazorpayInstance;
declare global { interface Window { Razorpay?: RazorpayCtor } }
function loadRazorpay(): Promise<RazorpayCtor> {
  return new Promise((resolve, reject) => {
    if (window.Razorpay) return resolve(window.Razorpay);
    const s = document.createElement("script");
    s.src = "https://checkout.razorpay.com/v1/checkout.js";
    s.async = true;
    s.onload = () => (window.Razorpay ? resolve(window.Razorpay) : reject(new Error("Razorpay failed to load")));
    s.onerror = () => reject(new Error("Could not load Razorpay. Check your internet connection."));
    document.body.appendChild(s);
  });
}

const TX: Record<CreditTransaction["type"], { label: string; tone: BadgeTone }> = {
  topup: { label: "Added", tone: "success" },
  call_charge: { label: "Call", tone: "neutral" },
  adjustment: { label: "Adjustment", tone: "info" },
  refund: { label: "Refund", tone: "info" },
};

/**
 * Usage & Credits. Data: GET credits (summary, alerts), GET credits/transactions, POST credits/orders +
 * orders/verify (Razorpay, only when online_payments_enabled), PATCH credits/alerts, POST alerts/test.
 */
export default function UsageScreen() {
  const credits = useCredits();
  const [topUp, setTopUp] = React.useState(false);
  const s = credits.data;

  return (
    <div>
      <PageHeader
        title="Usage & Credits"
        helper="Calls use credits by the minute. 1 credit = ₹1."
        actions={
          <Button onClick={() => setTopUp(true)} disabled={!s}>
            <Plus aria-hidden /> Add credits
          </Button>
        }
      />

      {credits.isError ? (
        <Card><ErrorState title="Couldn't load your credits" error={credits.error} onRetry={() => credits.refetch()} /></Card>
      ) : (
        <>
          <div className="mb-6 grid gap-4 lg:grid-cols-3">
            <Card className="lg:col-span-1">
              <CardHeader icon={Wallet} title="Balance" helper="What's left for calls." badge={s ? <PlanBadge plan={s.plan} /> : undefined} />
              <CardBody>
                {!s ? (
                  <Skeleton className="h-16 w-40" />
                ) : (
                  <>
                    <p className={`text-4xl font-semibold tabular-nums ${s.is_negative ? "text-cw-danger" : s.is_low ? "text-cw-warning" : "text-cw-text"}`}>{inr(s.balance_rupees)}</p>
                    <p className="mt-1 text-sm text-cw-muted">
                      About {Math.max(0, Math.floor(s.minutes_left))} min of calls at {inr(s.rate_rupees)}/min
                    </p>
                    <div className="mt-3 flex flex-wrap gap-1.5">
                      {s.is_blocked ? <Badge tone="danger">Calls stopped</Badge> : s.is_negative ? <Badge tone="danger">Below ₹0</Badge> : s.is_low ? <Badge tone="warning">Running low</Badge> : <Badge tone="success">Healthy</Badge>}
                    </div>
                  </>
                )}
              </CardBody>
            </Card>
            <div className="grid grid-cols-2 gap-3 lg:col-span-2">
              <Stat icon={IndianRupee} label="Spent this month" value={inr(s?.this_month.spent_rupees)} loading={!s} helper="Charged for calls." />
              <Stat icon={Clock} label="Minutes this month" value={Math.round(s?.this_month.minutes ?? 0)} loading={!s} helper="Billed call minutes." />
              <Stat icon={ReceiptText} label="Rates" value={s ? `${inr(s.rates.standard_rupees)} / ${inr(s.rates.premium_rupees)}` : "—"} loading={!s} helper="Per minute: Standard / Premium." />
              <Card className="p-4">
                <div className="flex items-center gap-2 text-sm text-cw-muted">
                  <ShieldCheck className="h-4 w-4" aria-hidden /> Spending limit
                </div>
                {s ? (
                  <>
                    <div className="mt-2">{s.enforcement_enabled ? <Badge tone="success">Enforced</Badge> : <Badge>Tracking only</Badge>}</div>
                    <p className="mt-1.5 text-xs text-cw-muted">
                      {s.enforcement_enabled
                        ? `Calls stop if the balance goes below -${inr(s.overdraft_limit_rupees).slice(1)}.`
                        : "Calls are counted but not stopped when credits run out."}
                    </p>
                  </>
                ) : (
                  <Skeleton className="mt-2 h-10 w-full" />
                )}
              </Card>
            </div>
          </div>

          <div className="grid gap-4 lg:grid-cols-3">
            <div className="lg:col-span-2"><Transactions /></div>
            <div>{s ? <AlertsCard key={s.alerts.alert_below_rupees + s.alerts.email + s.alerts.whatsapp} alerts={s.alerts} /> : <Skeleton className="h-72 w-full" />}</div>
          </div>
        </>
      )}

      {s ? <TopUpDialog open={topUp} summary={s} onClose={() => setTopUp(false)} /> : null}
    </div>
  );
}

function Transactions() {
  const orgId = useOrgId();
  const [type, setType] = React.useState("all");
  const tx = useQuery({
    queryKey: ["credit-transactions", orgId, type],
    queryFn: () => creditsApi.transactions(orgId!, type === "all" ? undefined : type),
    enabled: !!orgId,
  });
  const columns: Column<CreditTransaction>[] = [
    { key: "w", header: "When", cell: (t) => <span className="text-cw-muted">{formatWhen(t.created_at ?? undefined)}</span> },
    { key: "t", header: "Type", cell: (t) => <Badge tone={TX[t.type]?.tone ?? "neutral"}>{TX[t.type]?.label ?? t.type}</Badge> },
    { key: "d", header: "Details", cell: (t) => <span className="text-cw-muted">{t.description || (t.minutes ? `${t.minutes} min at ${inr(t.rate_rupees)}/min` : "—")}</span> },
    { key: "a", header: "Amount", cell: (t) => <span className={`tabular-nums ${t.amount_rupees >= 0 ? "text-cw-success" : "text-cw-text"}`}>{t.amount_rupees >= 0 ? "+" : "−"}{inr(Math.abs(t.amount_rupees))}</span> },
    { key: "b", header: "Balance after", cell: (t) => <span className="tabular-nums text-cw-muted">{inr(t.balance_after_rupees)}</span> },
  ];
  return (
    <Card>
      <CardHeader
        icon={ReceiptText}
        title="Credit history"
        helper="Your last 100 credit movements."
        action={
          <div className="w-36">
            <Select value={type} onValueChange={setType} ariaLabel="Type" options={[{ value: "all", label: "Everything" }, { value: "call_charge", label: "Calls" }, { value: "topup", label: "Added" }, { value: "adjustment", label: "Adjustments" }, { value: "refund", label: "Refunds" }]} />
          </div>
        }
      />
      {tx.isError ? (
        <ErrorState title="Couldn't load history" error={tx.error} onRetry={() => tx.refetch()} />
      ) : (
        <DataTable columns={columns} rows={tx.data} rowKey={(t) => t.id} loading={tx.isLoading} empty={<EmptyState icon={ReceiptText} title="Nothing here yet" helper="Each call and each top-up shows up here with the balance after it." />} />
      )}
    </Card>
  );
}

function AlertsCard({ alerts }: { alerts: CreditAlerts }) {
  const orgId = useOrgId();
  const qc = useQueryClient();
  const [below, setBelow] = React.useState(String(alerts.alert_below_rupees));
  const [whatsapp, setWhatsapp] = React.useState(alerts.whatsapp);
  const [email, setEmail] = React.useState(alerts.email);
  const [waOn, setWaOn] = React.useState(alerts.whatsapp_on);
  const [emailOn, setEmailOn] = React.useState(alerts.email_on);
  const amount = Number(below);
  const amountOk = Number.isInteger(amount) && amount >= 10;

  const save = useMutation({
    mutationFn: () => creditsApi.updateAlerts(orgId!, { alert_below_rupees: amount, whatsapp, email, whatsapp_on: waOn, email_on: emailOn }),
    onSuccess: () => (toast.success("Alert settings saved."), qc.invalidateQueries({ queryKey: qk.credits(orgId) })),
    onError: (e: Error) => toast.error(e.message || "Could not save"),
  });
  const test = useMutation({
    mutationFn: () => creditsApi.testAlert(orgId!),
    onSuccess: (r) => {
      const parts = [waOn ? `WhatsApp: ${r.data.whatsapp === "sent" ? "sent" : "not sent"}` : "", emailOn ? `Email: ${r.data.email === "sent" ? "sent" : "not sent"}` : ""].filter(Boolean);
      const sent = r.data.whatsapp === "sent" || r.data.email === "sent";
      (sent ? toast.success : toast.error)(parts.length ? `Test alert. ${parts.join(" · ")}` : "Turn on WhatsApp or email first.");
    },
    onError: (e: Error) => toast.error(e.message || "Could not send test"),
  });

  return (
    <Card>
      <CardHeader icon={Bell} title="Low balance alert" helper="We tell you once when the balance is low, below ₹0, or calls stop." />
      <CardBody className="space-y-4">
        <Field label="Alert me below (₹)" htmlFor="al-below" helper={amountOk ? undefined : "Enter ₹10 or more."}>
          <Input id="al-below" inputMode="numeric" value={below} onChange={(e) => setBelow(e.target.value.replace(/[^0-9]/g, ""))} />
        </Field>
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-sm">WhatsApp {alerts.whatsapp_ready ? null : <Badge className="ml-1">Coming soon</Badge>}</span>
            <Switch checked={waOn} onCheckedChange={setWaOn} ariaLabel="WhatsApp alerts" />
          </div>
          <Input aria-label="WhatsApp number" value={whatsapp} onChange={(e) => setWhatsapp(e.target.value)} placeholder={alerts.whatsapp_default || "+91"} disabled={!waOn} />
        </div>
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-sm">Email {alerts.email_ready ? null : <Badge className="ml-1">Coming soon</Badge>}</span>
            <Switch checked={emailOn} onCheckedChange={setEmailOn} ariaLabel="Email alerts" />
          </div>
          <Input aria-label="Alert email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder={alerts.email_default || "you@example.com"} disabled={!emailOn} />
        </div>
        <div className="flex gap-2">
          <Button onClick={() => save.mutate()} loading={save.isPending} disabled={!amountOk}>Save</Button>
          <Button variant="secondary" onClick={() => test.mutate()} loading={test.isPending}>Send a test</Button>
        </div>
      </CardBody>
    </Card>
  );
}

function TopUpDialog({ open, summary, onClose }: { open: boolean; summary: CreditsSummary; onClose: () => void }) {
  const orgId = useOrgId();
  const qc = useQueryClient();
  const [amount, setAmount] = React.useState(1000);
  const [custom, setCustom] = React.useState("");
  const [busy, setBusy] = React.useState(false);
  const value = custom ? Number(custom) : amount;
  const { min, max } = summary.topup_limits_rupees;
  const valid = Number.isInteger(value) && value >= min && value <= max;
  const minutes = valid && summary.rate_rupees ? Math.floor(value / summary.rate_rupees) : 0;
  const done = (msg: string) => {
    toast.success(msg);
    qc.invalidateQueries({ queryKey: qk.credits(orgId) });
    qc.invalidateQueries({ queryKey: ["credit-transactions", orgId] });
    onClose();
  };

  const pay = async () => {
    if (!valid || !orgId) return;
    setBusy(true);
    try {
      const order = await creditsApi.createOrder(orgId, value);
      const Razorpay = await loadRazorpay();
      const rz = new Razorpay({
        key: order.key_id,
        amount: order.amount_paise,
        currency: order.currency,
        name: order.name,
        description: order.description,
        order_id: order.order_id,
        notes: { organization: order.organization_name },
        theme: { color: "#5b3fd6" },
        handler: (resp: RazorpaySuccess) => {
          creditsApi
            .verifyOrder(orgId, resp)
            .then((r) => done(r.credited ? `₹${value.toLocaleString("en-IN")} added. New balance ${inr(r.balance_rupees)}.` : "Payment already added."))
            .catch(() => done("Payment received. Credits will appear in a moment."))
            .finally(() => setBusy(false));
        },
        modal: { ondismiss: () => setBusy(false) },
      });
      rz.on("payment.failed", (r) => {
        toast.error(r.error?.description || "Payment failed. No money was taken.");
        setBusy(false);
      });
      rz.open();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Could not start payment");
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(o) => !o && onClose()}
      title="Add call credits"
      helper={`Your plan: ${summary.plan === "premium" ? "Premium" : "Standard"} at ${inr(summary.rate_rupees)}/min.`}
      footer={
        <Button onClick={pay} loading={busy} disabled={!valid || !summary.online_payments_enabled} className="w-full">
          <CheckCircle2 aria-hidden /> {valid ? `Pay ₹${value.toLocaleString("en-IN")} · ${minutes} min` : `Enter ₹${min} or more`}
        </Button>
      }
    >
      <div className="space-y-4">
        <div className="grid grid-cols-2 gap-2" role="radiogroup" aria-label="Amount">
          {PACKS.map((p) => (
            <button
              key={p}
              role="radio"
              aria-checked={!custom && amount === p}
              onClick={() => (setAmount(p), setCustom(""))}
              className={`rounded-cw-lg border p-3 text-left ${!custom && amount === p ? "border-cw-brand bg-cw-brand-soft" : "border-cw-border hover:bg-cw-surface-2"}`}
            >
              <span className="block text-sm font-semibold">₹{p.toLocaleString("en-IN")}</span>
              <span className="block text-xs text-cw-muted">{summary.rate_rupees ? Math.floor(p / summary.rate_rupees) : 0} minutes</span>
            </button>
          ))}
        </div>
        <Field label={`Or enter an amount (₹${min}–₹${max.toLocaleString("en-IN")})`} htmlFor="tu-custom">
          <Input id="tu-custom" inputMode="numeric" value={custom} onChange={(e) => setCustom(e.target.value.replace(/[^0-9]/g, ""))} placeholder="e.g. 1500" />
        </Field>
        {summary.online_payments_enabled ? (
          <p className="text-center text-xs text-cw-subtle">Secure payment by Razorpay · UPI, cards, net banking</p>
        ) : (
          <p className="rounded-cw-md border border-cw-border bg-cw-surface-2 p-3 text-xs text-cw-muted">
            <Badge tone="warning" className="mr-1.5">Coming soon</Badge>
            Online payment isn&apos;t switched on yet. Contact Callwise to add credits.
          </p>
        )}
      </div>
    </Dialog>
  );
}
