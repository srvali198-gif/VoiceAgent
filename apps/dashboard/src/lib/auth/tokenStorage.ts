/**
 * Callwise AI Voice Operations — Token Storage Interface
 * In the secure BFF architecture, all JWT access and refresh tokens are strictly
 * managed inside HttpOnly Secure session cookies by the Next.js server.
 * Tokens NEVER touch browser JavaScript, Window memory, or localStorage.
 */

export const tokenStorage = {
  /**
   * Returns null as tokens are stored exclusively in HttpOnly cookies.
   */
  getToken: (): string | null => null,

  /**
   * No-op: Tokens are never stored in browser memory or localStorage.
   */
  setToken: (_token: string): void => {},

  /**
   * No-op: Cleared server-side via /api/auth/logout.
   */
  clearToken: (): void => {},

  /**
   * In cookie-based BFF architecture, token existence is managed via HttpOnly cookies.
   */
  hasToken: (): boolean => false,
};
