import { NextRequest, NextResponse } from "next/server";
import { SUPABASE_URL, SUPABASE_ANON_KEY } from "@/lib/server/supabaseConfig";
import {
  SITE_URL,
  ensureWorkspace,
  isSecureRequest,
  sessionCookies,
  supabaseErrorMessage,
  validateCsrf,
} from "@/lib/server/authSession";

const text = (v: unknown, max: number) => (typeof v === "string" ? v.trim().slice(0, max) : "");

/**
 * Create a Supabase Auth account.
 *
 * With "Confirm email" on (the project default) Supabase returns no session: the user gets a
 * confirmation email and we answer { needsConfirmation: true }. The workspace is created on
 * their first login. With "Confirm email" off Supabase returns a session: we set the session
 * cookies, create the workspace now and answer { session: true }.
 */
export async function POST(req: NextRequest) {
  try {
    if (!validateCsrf(req)) {
      return NextResponse.json(
        { success: false, message: "CSRF validation failed: cross-origin mutation prohibited." },
        { status: 403 }
      );
    }

    const body = await req.json().catch(() => ({}));
    const email = text(body.email, 320).toLowerCase();
    const password = typeof body.password === "string" ? body.password : "";
    const fullName = text(body.full_name, 200);
    const workspaceName = text(body.workspace_name, 255);
    const useCase = text(body.agent_use_case, 200);
    const language = text(body.primary_language, 100);

    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
      return NextResponse.json({ success: false, message: "Please enter a valid work email address." }, { status: 400 });
    }
    if (password.length < 6) {
      return NextResponse.json({ success: false, message: "Password must be at least 6 characters long." }, { status: 400 });
    }
    if (!fullName) {
      return NextResponse.json({ success: false, message: "Please enter your full name." }, { status: 400 });
    }

    const redirectTo = encodeURIComponent(`${SITE_URL}/login`);
    const res = await fetch(`${SUPABASE_URL}/auth/v1/signup?redirect_to=${redirectTo}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", apikey: SUPABASE_ANON_KEY },
      body: JSON.stringify({
        email,
        password,
        data: {
          full_name: fullName,
          workspace_name: workspaceName,
          agent_use_case: useCase,
          primary_language: language,
        },
      }),
    });
    const data = await res.json().catch(() => null);

    if (!res.ok) {
      return NextResponse.json(
        { success: false, message: supabaseErrorMessage(data, "Registration failed. Please try again.") },
        { status: res.status >= 500 ? 502 : 400 }
      );
    }

    // "Confirm email" off: Supabase signed the user in straight away.
    if (data?.access_token && data?.user) {
      await ensureWorkspace(data.access_token, data.user);
      const response = NextResponse.json({
        success: true,
        session: true,
        user: { id: data.user.id, email: data.user.email, user_metadata: data.user.user_metadata || {} },
      });
      for (const cookie of sessionCookies(data.access_token, data.refresh_token, data.expires_in, isSecureRequest(req))) {
        response.headers.append("Set-Cookie", cookie);
      }
      return response;
    }

    // "Confirm email" on. Supabase answers the same way for an address that is already
    // registered, so this message must not claim the account is new.
    return NextResponse.json({
      success: true,
      session: false,
      needsConfirmation: true,
      message: `Check your inbox: we sent a confirmation link to ${email}. Open it, then log in.`,
    });
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : "Internal registration error";
    return NextResponse.json({ success: false, message }, { status: 500 });
  }
}
