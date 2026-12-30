import { apiClient } from "./client";
import {
  KnowledgeDocumentResponse,
  KnowledgeSearchResult,
  PaginatedResponse,
  SuccessResponse,
} from "@/types/backend";

export interface ListKnowledgeParams {
  page?: number;
  pageSize?: number;
  category?: string;
}

export const knowledgeApi = {
  /**
   * List indexed RAG knowledge documents.
   * Endpoint: GET /api/v1/organizations/{organization_id}/knowledge
   */
  listDocuments: async (
    orgId: string,
    params: ListKnowledgeParams = {}
  ): Promise<PaginatedResponse<KnowledgeDocumentResponse>> => {
    const query = new URLSearchParams();
    query.set("page", String(params.page || 1));
    query.set("page_size", String(params.pageSize || 20));

    if (params.category && params.category !== "all") {
      query.set("category", params.category);
    }

    const endpoint = `/organizations/${orgId}/knowledge?${query.toString()}`;
    return apiClient.get<PaginatedResponse<KnowledgeDocumentResponse>>(endpoint, {
      organizationId: orgId,
    });
  },

  /**
   * Upload and vectorize a document (PDF, TXT, DOCX) for institutional RAG grounding.
   * Endpoint: POST /api/v1/organizations/{organization_id}/knowledge/upload
   */
  uploadDocument: async (
    orgId: string,
    file: File,
    category: string = "general",
    title?: string
  ): Promise<KnowledgeDocumentResponse> => {
    const formData = new FormData();
    formData.append("file", file);
    formData.append("category", category);
    if (title) {
      formData.append("title", title);
    }

    const endpoint = `/organizations/${orgId}/knowledge/upload`;
    const res = await apiClient.upload<SuccessResponse<KnowledgeDocumentResponse>>(endpoint, formData, {
      organizationId: orgId,
    });
    return res.data;
  },

  /**
   * Read the text of a PDF/Word/Excel/CSV/text file for an agent's knowledge (nothing stored).
   * Endpoint: POST /api/v1/organizations/{organization_id}/knowledge/extract
   */
  extractText: async (
    orgId: string,
    file: File
  ): Promise<{ title: string; filename: string; text: string; chars: number; truncated: boolean }> => {
    const formData = new FormData();
    formData.append("file", file);
    const endpoint = `/organizations/${orgId}/knowledge/extract`;
    const res = await apiClient.upload<
      SuccessResponse<{ title: string; filename: string; text: string; chars: number; truncated: boolean }>
    >(endpoint, formData, { organizationId: orgId, timeoutMs: 60000 });
    return res.data;
  },

  /**
   * Test search query against indexed RAG knowledge base.
   * Endpoint: POST /api/v1/organizations/{organization_id}/knowledge/search
   */
  searchKnowledge: async (
    orgId: string,
    query: string,
    limit: number = 3
  ): Promise<KnowledgeSearchResult[]> => {
    const endpoint = `/organizations/${orgId}/knowledge/search`;
    const res = await apiClient.post<SuccessResponse<KnowledgeSearchResult[]>>(
      endpoint,
      { query, top_k: limit },
      { organizationId: orgId }
    );
    return res.data;
  },

  /**
   * Delete knowledge document.
   * Endpoint: DELETE /api/v1/organizations/{organization_id}/knowledge/{document_id}
   */
  deleteDocument: async (orgId: string, documentId: string): Promise<boolean> => {
    const endpoint = `/organizations/${orgId}/knowledge/${documentId}`;
    const res = await apiClient.delete<SuccessResponse<{ id: string; deleted: boolean }>>(endpoint, {
      organizationId: orgId,
    });
    return res.data?.deleted ?? true;
  },
};
