"use client";

import * as React from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { BookOpen, FileText, Info, Search, Trash2, Upload } from "lucide-react";
import { PageHeader } from "@/components/cw/shell/Shell";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  DataTable,
  Dialog,
  EmptyState,
  ErrorState,
  Input,
  Select,
  toast,
  type BadgeTone,
  type Column,
} from "@/components/cw/ui";
import { formatWhen } from "@/components/cw/domain/badges";
import { knowledgeApi } from "@/lib/api/knowledgeApi";
import { qk, useKnowledge, useOrgId } from "@/lib/query/hooks";
import type { KnowledgeDocumentResponse, KnowledgeSearchResult } from "@/types/backend";

// Same list the backend accepts (shield-backend knowledge_files.ALLOWED_CATEGORIES).
const CATEGORIES = [
  { value: "general", label: "General" },
  { value: "admissions", label: "Admissions" },
  { value: "courses", label: "Courses" },
  { value: "fees", label: "Fees" },
  { value: "hostel", label: "Hostel" },
  { value: "placements", label: "Placements" },
  { value: "policy", label: "Policy" },
];
const ACCEPT = ".pdf,.docx,.txt,.md,.csv,.xlsx";
const MAX_MB = 15;

const STATUS: Record<string, { tone: BadgeTone; label: string }> = {
  indexed: { tone: "success", label: "Ready" },
  processing: { tone: "info", label: "Reading" },
  pending: { tone: "info", label: "Waiting" },
  failed: { tone: "danger", label: "Failed" },
};

function size(b?: number | null) {
  if (!b) return "—";
  return b > 1024 * 1024 ? `${(b / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`;
}

/**
 * Knowledge Base. Data: GET/POST/DELETE /organizations/{id}/knowledge and POST .../knowledge/search.
 * Note: the voice engine only searches these documents for agents WITHOUT their own instructions
 * (manager.py skips RAG when session.system_prompt is set), so the screen says that plainly.
 */
export default function KnowledgeScreen() {
  const orgId = useOrgId();
  const qc = useQueryClient();
  const docs = useKnowledge();
  const fileRef = React.useRef<HTMLInputElement>(null);
  const [category, setCategory] = React.useState("general");
  const [confirm, setConfirm] = React.useState<KnowledgeDocumentResponse | null>(null);

  const upload = useMutation({
    mutationFn: (f: File) => knowledgeApi.uploadDocument(orgId!, f, category),
    onSuccess: (d) => {
      toast.success(`"${d.title}" added. It's being read now.`);
      qc.invalidateQueries({ queryKey: qk.knowledge(orgId) });
    },
    onError: (e: Error) => toast.error(e.message || "Upload failed"),
  });
  const del = useMutation({
    mutationFn: (id: string) => knowledgeApi.deleteDocument(orgId!, id),
    onSuccess: () => {
      toast.success("Document removed");
      setConfirm(null);
      qc.invalidateQueries({ queryKey: qk.knowledge(orgId) });
    },
    onError: (e: Error) => toast.error(e.message || "Couldn't remove it"),
  });

  const onFile = (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (!f) return;
    if (f.size > MAX_MB * 1024 * 1024) return toast.error(`That file is over ${MAX_MB} MB.`);
    upload.mutate(f);
  };

  const items = docs.data?.items ?? [];
  const columns: Column<KnowledgeDocumentResponse>[] = [
    {
      key: "t",
      header: "Document",
      cell: (d) => (
        <div className="flex items-center gap-2">
          <FileText className="h-4 w-4 shrink-0 text-cw-subtle" aria-hidden />
          <div className="min-w-0">
            <p className="truncate font-medium">{d.title}</p>
            {d.status === "failed" && d.error_message ? <p className="truncate text-xs text-cw-danger">{d.error_message}</p> : null}
          </div>
        </div>
      ),
    },
    { key: "c", header: "Topic", cell: (d) => <span className="capitalize">{d.category}</span> },
    { key: "s", header: "Status", cell: (d) => <Badge tone={STATUS[d.status]?.tone ?? "neutral"}>{STATUS[d.status]?.label ?? d.status}</Badge> },
    { key: "p", header: "Pieces", cell: (d) => <span className="tabular-nums text-cw-muted">{d.chunk_count ?? d.total_chunks ?? "—"}</span> },
    { key: "z", header: "Size", cell: (d) => <span className="text-cw-muted">{size(d.file_size_bytes)}</span> },
    { key: "w", header: "Added", cell: (d) => <span className="text-cw-muted">{formatWhen(d.created_at)}</span> },
    {
      key: "x",
      header: "",
      cell: (d) => (
        <Button variant="ghost" size="icon" aria-label={`Remove ${d.title}`} onClick={(e) => (e.stopPropagation(), setConfirm(d))}>
          <Trash2 aria-hidden />
        </Button>
      ),
    },
  ];

  return (
    <div>
      <PageHeader
        title="Knowledge Base"
        helper="Documents about your business: fees, courses, timings, policies. Upload once, then test what an agent would find."
        actions={
          <div className="flex items-center gap-2">
            <div className="w-36">
              <Select value={category} onValueChange={setCategory} options={CATEGORIES} ariaLabel="Topic for the next upload" />
            </div>
            <Button onClick={() => fileRef.current?.click()} loading={upload.isPending} disabled={!orgId}>
              <Upload aria-hidden /> Upload document
            </Button>
            <input ref={fileRef} type="file" accept={ACCEPT} className="hidden" onChange={onFile} />
          </div>
        }
      />

      <div className="mb-6 flex gap-3 rounded-cw-lg border border-cw-border bg-cw-surface-2 p-4 text-sm">
        <Info className="mt-0.5 h-4 w-4 shrink-0 text-cw-brand" aria-hidden />
        <p className="text-cw-muted">
          <span className="font-medium text-cw-text">Who reads these on calls: </span>
          agents that use the shared library. An agent with its own instructions (set when you hire it) answers from those
          instructions only, so this library stays out of its calls. To change what such an agent knows, edit it in AI Agents.
        </p>
      </div>

      <Card className="mb-6">
        <CardHeader icon={BookOpen} title="Documents" helper={`PDF, Word, Excel, CSV or text, up to ${MAX_MB} MB each.`} badge={docs.data ? <Badge>{docs.data.total ?? items.length}</Badge> : undefined} />
        {docs.isError ? (
          <ErrorState title="Couldn't load documents" error={docs.error} onRetry={() => docs.refetch()} />
        ) : (
          <DataTable
            columns={columns}
            rows={items}
            rowKey={(d) => d.id}
            loading={docs.isLoading}
            empty={
              <EmptyState
                icon={BookOpen}
                title="No documents yet"
                helper="Upload a fee sheet, brochure or FAQ. We split it into small pieces so the right one can be found from a caller's question."
                action={<Button onClick={() => fileRef.current?.click()}><Upload aria-hidden /> Upload your first document</Button>}
              />
            }
          />
        )}
      </Card>

      <SearchTester hasDocs={items.some((d) => d.status === "indexed")} />

      <Dialog
        open={!!confirm}
        onOpenChange={(o) => !o && setConfirm(null)}
        title="Remove this document?"
        helper={confirm ? `"${confirm.title}" and its pieces will be deleted. This can't be undone.` : undefined}
        footer={
          <>
            <Button variant="secondary" onClick={() => setConfirm(null)}>Keep it</Button>
            <Button variant="danger" loading={del.isPending} onClick={() => confirm && del.mutate(confirm.id)}>Remove</Button>
          </>
        }
      >
        <p className="text-sm text-cw-muted">Agents using the shared library won&apos;t find it on calls any more.</p>
      </Dialog>
    </div>
  );
}

function SearchTester({ hasDocs }: { hasDocs: boolean }) {
  const orgId = useOrgId();
  const [q, setQ] = React.useState("");
  const search = useMutation({ mutationFn: (query: string) => knowledgeApi.searchKnowledge(orgId!, query, 3) });
  const results: KnowledgeSearchResult[] = search.data ?? [];

  return (
    <Card>
      <CardHeader icon={Search} title="Test a caller's question" helper="Type what a caller might ask. You'll see the 3 pieces an agent would get, best match first." />
      <CardBody>
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (q.trim()) search.mutate(q.trim());
          }}
        >
          <Input id="kb-q" aria-label="Caller question" value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. What is the fee for the JEE long-term course?" disabled={!hasDocs} />
          <Button type="submit" loading={search.isPending} disabled={!q.trim() || !hasDocs}>Search</Button>
        </form>
        {!hasDocs ? (
          <p className="mt-3 text-xs text-cw-subtle">Available once a document shows Ready.</p>
        ) : search.isError ? (
          <ErrorState title="Search failed" error={search.error} onRetry={() => search.mutate(q.trim())} className="py-4" />
        ) : search.isSuccess && results.length === 0 ? (
          <EmptyState icon={Search} title="Nothing matched" helper="An agent would say it doesn't have that detail and offer a follow-up. Add a document that covers it." className="py-6" />
        ) : (
          <ol className="mt-4 space-y-3">
            {results.map((r, i) => (
              <li key={r.chunk_id} className="rounded-cw-lg border border-cw-border p-3">
                <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
                  <span className="font-semibold text-cw-text">#{i + 1}</span>
                  <span className="text-cw-muted">{r.document_title}</span>
                  <Badge className="capitalize">{r.category}</Badge>
                  <span className="ml-auto tabular-nums text-cw-subtle">match {Math.round(r.score * 100)}%</span>
                </div>
                <p className="whitespace-pre-line text-sm text-cw-text">{r.content}</p>
              </li>
            ))}
          </ol>
        )}
      </CardBody>
    </Card>
  );
}
