/**
 * Supabase settings for the server-side auth routes (login, logout, session, BFF proxy).
 *
 * Only the project URL and the publishable (anon) key belong here: both are public by
 * design. Secret keys (sb_secret_..., service_role) must never be read by the dashboard.
 */

export const SUPABASE_URL: string = (
  process.env.SUPABASE_URL ||
  process.env.NEXT_PUBLIC_SUPABASE_URL ||
  ""
).replace(/\/+$/, "");

export const SUPABASE_ANON_KEY: string =
  process.env.SUPABASE_ANON_KEY ||
  process.env.SUPABASE_PUBLISHABLE_KEY ||
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ||
  "";

if (SUPABASE_ANON_KEY.startsWith("sb_secret_") || /service_role/i.test(SUPABASE_ANON_KEY)) {
  // A secret key here would be sent to Supabase from a public-facing route; refuse loudly.
  throw new Error("SUPABASE_ANON_KEY must be the publishable key, not a secret/service-role key.");
}
