"use client";

import * as React from "react";
import * as TabsPrimitive from "@radix-ui/react-tabs";
import * as TooltipPrimitive from "@radix-ui/react-tooltip";
import { AlertTriangle, ChevronLeft, ChevronRight, RotateCw, type LucideIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import { Button } from "./button";

/* ── Badge ─────────────────────────────────────────────────────────── */

export type BadgeTone = "neutral" | "success" | "warning" | "danger" | "info" | "premium" | "brand";

const toneClass: Record<BadgeTone, string> = {
  neutral: "bg-cw-surface-2 text-cw-muted",
  success: "bg-cw-success-soft text-cw-success",
  warning: "bg-cw-warning-soft text-cw-warning",
  danger: "bg-cw-danger-soft text-cw-danger",
  info: "bg-cw-info-soft text-cw-info",
  premium: "bg-cw-premium-soft text-cw-premium",
  brand: "bg-cw-brand-soft text-cw-brand",
};

export function Badge({
  tone = "neutral",
  children,
  className,
  dot = false,
}: {
  tone?: BadgeTone;
  children: React.ReactNode;
  className?: string;
  dot?: boolean;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium",
        toneClass[tone],
        className
      )}
    >
      {dot && <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden />}
      {children}
    </span>
  );
}

/* ── Card ──────────────────────────────────────────────────────────── */

export function Card({ className, children, ...props }: React.HTMLAttributes<HTMLDivElement>) {
  return (
    <div className={cn("rounded-cw-lg border border-cw-border bg-cw-surface shadow-cw", className)} {...props}>
      {children}
    </div>
  );
}

/** The one card header used everywhere: icon + title + one-line + badge. */
export function CardHeader({
  icon: Icon,
  title,
  helper,
  badge,
  action,
}: {
  icon?: LucideIcon;
  title: string;
  helper?: string;
  badge?: React.ReactNode;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex items-start gap-3 p-4 pb-3">
      {Icon && (
        <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-cw bg-cw-surface-2 text-cw-muted">
          <Icon className="h-4 w-4" aria-hidden />
        </span>
      )}
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <h3 className="text-sm font-semibold text-cw-text">{title}</h3>
          {badge}
        </div>
        {helper && <p className="mt-0.5 text-xs text-cw-muted">{helper}</p>}
      </div>
      {action}
    </div>
  );
}

export function CardBody({ className, children }: { className?: string; children: React.ReactNode }) {
  return <div className={cn("px-4 pb-4", className)}>{children}</div>;
}

/* ── Skeleton / EmptyState / ErrorState ────────────────────────────── */

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("cw-skeleton rounded-cw-sm", className)} aria-hidden />;
}

export function EmptyState({
  icon: Icon,
  title,
  helper,
  action,
  className,
}: {
  icon: LucideIcon;
  title: string;
  helper: string;
  action?: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("flex flex-col items-center justify-center px-6 py-10 text-center", className)}>
      <span className="mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-cw-surface-2 text-cw-muted">
        <Icon className="h-5 w-5" aria-hidden />
      </span>
      <p className="text-sm font-semibold text-cw-text">{title}</p>
      <p className="mt-1 max-w-sm text-xs text-cw-muted">{helper}</p>
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function ErrorState({
  title = "Couldn't load this",
  error,
  onRetry,
  className,
}: {
  title?: string;
  error?: unknown;
  onRetry?: () => void;
  className?: string;
}) {
  const message = error instanceof Error ? error.message : typeof error === "string" ? error : undefined;
  return (
    <div role="alert" className={cn("flex flex-col items-center px-6 py-8 text-center", className)}>
      <span className="mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-cw-danger-soft text-cw-danger">
        <AlertTriangle className="h-5 w-5" aria-hidden />
      </span>
      <p className="text-sm font-semibold text-cw-text">{title}</p>
      {message && <p className="mt-1 max-w-sm text-xs text-cw-muted">{message}</p>}
      {onRetry && (
        <Button variant="secondary" size="sm" className="mt-4" onClick={onRetry}>
          <RotateCw aria-hidden /> Try again
        </Button>
      )}
    </div>
  );
}

/* ── Tabs ──────────────────────────────────────────────────────────── */

export function Tabs({
  value,
  onValueChange,
  tabs,
  className,
}: {
  value: string;
  onValueChange: (v: string) => void;
  tabs: { value: string; label: string; count?: number }[];
  className?: string;
}) {
  return (
    <TabsPrimitive.Root value={value} onValueChange={onValueChange} className={className}>
      <TabsPrimitive.List className="inline-flex gap-1 rounded-cw bg-cw-surface-2 p-1" aria-label="Filter">
        {tabs.map((t) => (
          <TabsPrimitive.Trigger
            key={t.value}
            value={t.value}
            className="rounded-cw-sm px-3 py-1 text-[13px] font-medium text-cw-muted outline-none transition-colors focus-visible:ring-2 focus-visible:ring-[var(--cw-ring)] data-[state=active]:bg-cw-surface data-[state=active]:text-cw-text data-[state=active]:shadow-cw"
          >
            {t.label}
            {typeof t.count === "number" && <span className="ml-1.5 text-cw-subtle">{t.count}</span>}
          </TabsPrimitive.Trigger>
        ))}
      </TabsPrimitive.List>
    </TabsPrimitive.Root>
  );
}

/* ── Tooltip ───────────────────────────────────────────────────────── */

export function Tooltip({ content, children }: { content: React.ReactNode; children: React.ReactNode }) {
  return (
    <TooltipPrimitive.Provider delayDuration={200}>
      <TooltipPrimitive.Root>
        <TooltipPrimitive.Trigger asChild>{children}</TooltipPrimitive.Trigger>
        <TooltipPrimitive.Portal>
          <TooltipPrimitive.Content
            sideOffset={6}
            className="z-50 max-w-xs rounded-cw-sm bg-cw-text px-2.5 py-1.5 text-xs text-cw-bg shadow-cw-lg"
          >
            {content}
          </TooltipPrimitive.Content>
        </TooltipPrimitive.Portal>
      </TooltipPrimitive.Root>
    </TooltipPrimitive.Provider>
  );
}

/* ── DataTable + Pagination ────────────────────────────────────────── */

export interface Column<T> {
  key: string;
  header: string;
  cell: (row: T) => React.ReactNode;
  className?: string;
}

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  onRowClick,
  loading,
  empty,
  skeletonRows = 5,
}: {
  columns: Column<T>[];
  rows: T[] | undefined;
  rowKey: (row: T) => string;
  onRowClick?: (row: T) => void;
  loading?: boolean;
  empty?: React.ReactNode;
  skeletonRows?: number;
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead>
          <tr className="border-b border-cw-border">
            {columns.map((c) => (
              <th key={c.key} scope="col" className={cn("px-4 py-2 text-xs font-medium text-cw-muted", c.className)}>
                {c.header}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {loading &&
            Array.from({ length: skeletonRows }).map((_, i) => (
              <tr key={`sk-${i}`} className="border-b border-cw-border last:border-0">
                {columns.map((c) => (
                  <td key={c.key} className="px-4 py-3">
                    <Skeleton className="h-4 w-24" />
                  </td>
                ))}
              </tr>
            ))}
          {!loading &&
            rows?.map((row) => (
              <tr
                key={rowKey(row)}
                onClick={onRowClick ? () => onRowClick(row) : undefined}
                onKeyDown={
                  onRowClick
                    ? (e) => {
                        if (e.key === "Enter" || e.key === " ") {
                          e.preventDefault();
                          onRowClick(row);
                        }
                      }
                    : undefined
                }
                tabIndex={onRowClick ? 0 : undefined}
                className={cn(
                  "border-b border-cw-border last:border-0",
                  onRowClick && "cursor-pointer hover:bg-cw-surface-2 focus-visible:bg-cw-surface-2 focus-visible:outline-none"
                )}
              >
                {columns.map((c) => (
                  <td key={c.key} className={cn("px-4 py-3 text-cw-text", c.className)}>
                    {c.cell(row)}
                  </td>
                ))}
              </tr>
            ))}
        </tbody>
      </table>
      {!loading && rows && rows.length === 0 && empty}
    </div>
  );
}

export function Pagination({
  page,
  pageSize,
  total,
  onPageChange,
}: {
  page: number;
  pageSize: number;
  total: number;
  onPageChange: (p: number) => void;
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  if (total <= pageSize) return null;
  return (
    <div className="flex items-center justify-between border-t border-cw-border px-4 py-2 text-xs text-cw-muted">
      <span>
        {(page - 1) * pageSize + 1}–{Math.min(page * pageSize, total)} of {total}
      </span>
      <div className="flex gap-1">
        <Button variant="ghost" size="icon" aria-label="Previous page" disabled={page <= 1} onClick={() => onPageChange(page - 1)}>
          <ChevronLeft />
        </Button>
        <Button variant="ghost" size="icon" aria-label="Next page" disabled={page >= pages} onClick={() => onPageChange(page + 1)}>
          <ChevronRight />
        </Button>
      </div>
    </div>
  );
}

/* ── Stat (metric card) ───────────────────────────────────────────── */

export function Stat({
  icon: Icon,
  label,
  value,
  helper,
  loading,
}: {
  icon: LucideIcon;
  label: string;
  value: React.ReactNode;
  helper?: string;
  loading?: boolean;
}) {
  return (
    <Card className="p-4">
      <div className="flex items-center gap-2 text-xs font-medium text-cw-muted">
        <Icon className="h-4 w-4" aria-hidden />
        {label}
      </div>
      <div className="mt-2 text-2xl font-semibold tabular-nums text-cw-text">
        {loading ? <Skeleton className="h-7 w-20" /> : value}
      </div>
      {helper && <p className="mt-1 text-xs text-cw-muted">{helper}</p>}
    </Card>
  );
}
