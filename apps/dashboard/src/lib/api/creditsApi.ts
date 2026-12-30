import { apiClient } from "./client";

interface Envelope<T> {
  success: boolean;
  data: T;
  message?: string;
}

export interface CreditsSummary {
  balance_paise: number;
  balance_rupees: number;
  plan: "standard" | "premium";
  rate_rupees: number;
  overdraft_limit_rupees: number;
  low_balance_rupees: number;
  is_low: boolean;
  is_negative: boolean;
  is_blocked: boolean;
  enforcement_enabled: boolean;
  minutes_left: number;
  rates: { standard_rupees: number; premium_rupees: number };
  this_month: { spent_rupees: number; minutes: number };
  online_payments_enabled: boolean;
  razorpay_key_id: string | null;
  topup_limits_rupees: { min: number; max: number };
  alerts: CreditAlerts;
}

export interface CreditAlerts {
  alert_below_rupees: number;
  email: string;
  whatsapp: string;
  email_on: boolean;
  whatsapp_on: boolean;
  email_default: string;
  whatsapp_default: string;
  email_ready: boolean;
  whatsapp_ready: boolean;
  last_alert: "low" | "negative" | "stopped" | null;
  last_alert_at: string | null;
}

export interface CreditTransaction {
  id: string;
  type: "topup" | "call_charge" | "adjustment" | "refund";
  amount_rupees: number;
  balance_after_rupees: number;
  minutes: number | null;
  rate_rupees: number | null;
  call_id: string | null;
  description: string | null;
  created_at: string | null;
}

export interface CreditOrder {
  order_id: string;
  amount_paise: number;
  currency: string;
  key_id: string;
  name: string;
  description: string;
  organization_name: string;
}

const base = (orgId: string) => `/organizations/${orgId}/credits`;
const opts = (orgId: string) => ({ organizationId: orgId, timeoutMs: 30000 });

export const creditsApi = {
  summary: async (orgId: string) => (await apiClient.get<Envelope<CreditsSummary>>(base(orgId), opts(orgId))).data,
  transactions: async (orgId: string, type?: string) =>
    (await apiClient.get<Envelope<CreditTransaction[]>>(`${base(orgId)}/transactions?limit=100${type ? `&type=${type}` : ""}`, opts(orgId))).data,
  createOrder: async (orgId: string, amountRupees: number) =>
    (await apiClient.post<Envelope<CreditOrder>>(`${base(orgId)}/orders`, { amount_rupees: amountRupees }, opts(orgId))).data,
  updateAlerts: async (orgId: string, body: Partial<Pick<CreditAlerts, "alert_below_rupees" | "email" | "whatsapp" | "email_on" | "whatsapp_on">>) =>
    (await apiClient.patch<Envelope<CreditAlerts>>(`${base(orgId)}/alerts`, body, opts(orgId))).data,
  testAlert: async (orgId: string) =>
    (await apiClient.post<Envelope<{ level: string; email: string; whatsapp: string }>>(`${base(orgId)}/alerts/test`, {}, opts(orgId))),
  verifyOrder: async (orgId: string, body: { razorpay_order_id: string; razorpay_payment_id: string; razorpay_signature: string }) =>
    (await apiClient.post<Envelope<{ credited: boolean; balance_rupees: number }>>(`${base(orgId)}/orders/verify`, body, opts(orgId))).data,
};
