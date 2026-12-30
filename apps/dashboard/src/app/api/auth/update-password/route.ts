import { NextRequest, NextResponse } from "next/server";
import { SUPABASE_URL, SUPABASE_ANON_KEY } from "@/lib/server/supabaseConfig";
import { supabaseErrorMessage, validateCsrf } from "@/lib/server/authSession";

/**
 * Set a new password with the one-time recovery token from a Supabase reset email
 * (the /reset-password page reads it from the link). The user then logs in normally.
 */
export async function POST(req: NextRequest) {
  if (!validateCsrf(req)) {
    return NextResponse.json(
      { success: false, message: "CSRF validation failed: cross-origin mutation prohibited." },
      { status: 403 }
    );
  }

  const body = await req.json().catch(() => ({}));
  const accessToken = typeof body.access_token === "string" ? body.access_token : "";
  const password = typeof body.password === "string" ? body.password : "";
  if (!accessToken) {
    return NextResponse.json({ success: false, message: "This reset link is invalid or has expired." }, { status: 400 });
  }
  if (password.length < 6) {
    return NextResponse.json({ success: false, message: "Password must be at least 6 characters long." }, { status: 400 });
  }

  try {
    const res = await fetch(`${SUPABASE_URL}/auth/v1/user`, {
      method: "PUT",
      headers: {
        "Content-Type": "application/json",
        apikey: SUPABASE_ANON_KEY,
        Authorization: `Bearer ${accessToken}`,
      },
      body: JSON.stringify({ password }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => null);
      const message =
        res.status === 401 || res.status === 403
          ? "This reset link is invalid or has expired. Please request a new one."
          : supabaseErrorMessage(data, "Could not update the password. Please try again.");
      return NextResponse.json({ success: false, message }, { status: res.status === 422 ? 400 : res.status });
    }
    return NextResponse.json({ success: true, message: "Password updated. You can now log in." });
  } catch {
    return NextResponse.json({ success: false, message: "Could not reach the authentication service." }, { status: 502 });
  }
}
