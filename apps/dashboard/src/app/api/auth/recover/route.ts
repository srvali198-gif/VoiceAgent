import { NextRequest, NextResponse } from "next/server";
import { SUPABASE_URL, SUPABASE_ANON_KEY } from "@/lib/server/supabaseConfig";
import { SITE_URL, validateCsrf } from "@/lib/server/authSession";

/**
 * Send a Supabase password-reset email. Always answers with the same message, so the
 * response does not reveal whether an address has an account.
 */
export async function POST(req: NextRequest) {
  if (!validateCsrf(req)) {
    return NextResponse.json(
      { success: false, message: "CSRF validation failed: cross-origin mutation prohibited." },
      { status: 403 }
    );
  }

  const body = await req.json().catch(() => ({}));
  const email = typeof body.email === "string" ? body.email.trim().toLowerCase() : "";
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
    return NextResponse.json({ success: false, message: "Please enter a valid email address." }, { status: 400 });
  }

  try {
    const redirectTo = encodeURIComponent(`${SITE_URL}/reset-password`);
    const res = await fetch(`${SUPABASE_URL}/auth/v1/recover?redirect_to=${redirectTo}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", apikey: SUPABASE_ANON_KEY },
      body: JSON.stringify({ email }),
    });
    if (res.status === 429) {
      return NextResponse.json(
        { success: false, message: "Too many reset requests. Please wait a minute and try again." },
        { status: 429 }
      );
    }
    if (!res.ok) {
      console.warn(`[auth] password recovery request failed: Supabase answered ${res.status}`);
    }
  } catch {
    console.warn("[auth] password recovery request failed: Supabase unreachable");
  }

  return NextResponse.json({
    success: true,
    message: `If an account exists for ${email}, a password reset link is on its way.`,
  });
}
