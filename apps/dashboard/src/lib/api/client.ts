import { ENV } from "@/lib/config/env";
import { tokenStorage } from "@/lib/auth/tokenStorage";

export interface RequestOptions extends RequestInit {
  timeoutMs?: number;
  organizationId?: string;
}

export class ApiError extends Error {
  status: number;
  code: string;
  details?: unknown;

  constructor(message: string, status: number, code: string = "API_ERROR", details?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export async function apiClient<T>(
  endpoint: string,
  options: RequestOptions = {}
): Promise<T> {
  const { timeoutMs = 12000, organizationId, ...customConfig } = options;

  // Normalize endpoint URL against ENV.API_BASE_URL
  const url = endpoint.startsWith("http")
    ? endpoint
    : `${ENV.API_BASE_URL}${endpoint.startsWith("/") ? "" : "/"}${endpoint}`;

  // Retrieve token and active organization from client storage
  const token: string | null = tokenStorage.getToken();
  let activeOrgId: string | null = organizationId || null;

  if (typeof window !== "undefined") {
    if (!activeOrgId) {
      activeOrgId = localStorage.getItem(ENV.ORG_ID_KEY);
    }
  }

  const isFormData = customConfig.body instanceof FormData;

  const headers: Record<string, string> = {
    ...(isFormData ? {} : { "Content-Type": "application/json" }),
    Accept: "application/json",
    ...(customConfig.headers as Record<string, string>),
  };

  if (token) {
    headers["Authorization"] = `Bearer ${token}`;
  }

  if (activeOrgId) {
    headers["X-Organization-Id"] = activeOrgId;
  }

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

  const config: RequestInit = {
    ...customConfig,
    credentials: customConfig.credentials || "same-origin",
    headers,
    signal: controller.signal,
  };

  try {
    const response = await fetch(url, config);
    clearTimeout(timeoutId);

    if (!response.ok) {
      let errorBody: Record<string, unknown> | string | null = null;
      try {
        errorBody = await response.json();
      } catch {
        errorBody = await response.text();
      }

      let message = `API request failed with status ${response.status}`;
      let code = "API_ERROR";
      let details: unknown = errorBody;

      if (typeof errorBody === "object" && errorBody !== null) {
        const bodyRecord = errorBody as Record<string, unknown>;
        if (bodyRecord.error && typeof bodyRecord.error === "object") {
          const errObj = bodyRecord.error as Record<string, unknown>;
          message = (errObj.message as string) || message;
          code = (errObj.code as string) || code;
          details = errObj.details || errorBody;
        } else if (bodyRecord.detail) {
          message = typeof bodyRecord.detail === "string" ? bodyRecord.detail : JSON.stringify(bodyRecord.detail);
          code = "VALIDATION_ERROR";
        } else if (bodyRecord.message) {
          message = bodyRecord.message as string;
        }
      }

      // If unauthorized, trigger session invalidation if token is expired
      if (response.status === 401 && typeof window !== "undefined") {
        if (code === "UNAUTHORIZED" && message.toLowerCase().includes("expired")) {
          tokenStorage.clearToken();
        }
      }

      throw new ApiError(message, response.status, code, details);
    }

    // Handle 204 No Content
    if (response.status === 204) {
      return {} as T;
    }

    const data = await response.json();
    return data as T;
  } catch (error: unknown) {
    clearTimeout(timeoutId);

    if (error instanceof ApiError) {
      throw error;
    }

    const errObj = error as { name?: string; message?: string };
    if (errObj?.name === "AbortError") {
      throw new ApiError(`Request timeout after ${timeoutMs}ms`, 408, "TIMEOUT");
    }

    throw new ApiError(
      errObj?.message || "Network error. Backend service is currently unreachable.",
      0,
      "NETWORK_ERROR",
      error
    );
  }
}

// Convenient typed HTTP helpers
apiClient.get = <T>(endpoint: string, options?: RequestOptions): Promise<T> =>
  apiClient<T>(endpoint, { ...options, method: "GET" });

apiClient.post = <T>(endpoint: string, body?: unknown, options?: RequestOptions): Promise<T> =>
  apiClient<T>(endpoint, {
    ...options,
    method: "POST",
    body: body instanceof FormData ? body : JSON.stringify(body ?? {}),
  });

apiClient.put = <T>(endpoint: string, body?: unknown, options?: RequestOptions): Promise<T> =>
  apiClient<T>(endpoint, {
    ...options,
    method: "PUT",
    body: body instanceof FormData ? body : JSON.stringify(body ?? {}),
  });

apiClient.patch = <T>(endpoint: string, body?: unknown, options?: RequestOptions): Promise<T> =>
  apiClient<T>(endpoint, {
    ...options,
    method: "PATCH",
    body: body instanceof FormData ? body : JSON.stringify(body ?? {}),
  });

apiClient.delete = <T>(endpoint: string, options?: RequestOptions): Promise<T> =>
  apiClient<T>(endpoint, { ...options, method: "DELETE" });

apiClient.upload = <T>(endpoint: string, formData: FormData, options?: RequestOptions): Promise<T> =>
  apiClient<T>(endpoint, {
    ...options,
    method: "POST",
    body: formData,
  });
