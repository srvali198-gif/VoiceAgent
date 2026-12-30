"use client";

import React, { useState } from "react";

interface GoogleSignInButtonProps {
  mode: "login" | "signup";
  /** Workspace name typed on the sign-up form, used when a new workspace is created. */
  workspaceName?: string;
}

/**
 * "Continue with Google". A full-page navigation to /api/auth/google, which hands over to
 * Supabase Auth and Google; the browser comes back signed in on /dashboard.
 */
export default function GoogleSignInButton({ mode, workspaceName = "" }: GoogleSignInButtonProps) {
  const [leaving, setLeaving] = useState(false);
  const workspace = mode === "signup" ? workspaceName.trim() : "";
  const href = workspace ? `/api/auth/google?workspace=${encodeURIComponent(workspace)}` : "/api/auth/google";

  return (
    <div>
      <a
        href={href}
        onClick={() => setLeaving(true)}
        aria-busy={leaving}
        className="w-full bg-white hover:bg-slate-50 border border-slate-300 text-slate-800 font-bold py-2.5 sm:py-3 rounded-full text-xs sm:text-sm transition-all duration-200 flex items-center justify-center gap-2.5 shadow-2xs cursor-pointer"
      >
        {leaving ? (
          <div className="w-4 h-4 border-2 border-slate-300 border-t-slate-700 rounded-full animate-spin" />
        ) : (
          <svg className="w-4 h-4" viewBox="0 0 48 48" aria-hidden="true">
            <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.9 1.2 8 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
            <path fill="#FF3D00" d="M6.3 14.7l6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.9 1.2 8 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
            <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-8l-6.5 5C9.5 39.6 16.2 44 24 44z" />
            <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
          </svg>
        )}
        <span>Continue with Google</span>
      </a>
      {mode === "signup" && (
        <p className="mt-1.5 text-center text-[10.5px] text-slate-500">
          By continuing with Google you agree to the <a className="underline" href="/terms" target="_blank" rel="noopener">Terms of Service</a> and acknowledge the <a className="underline" href="/privacy" target="_blank" rel="noopener">Privacy Policy</a>.
        </p>
      )}
      <div className="my-4 flex items-center gap-3 text-[10px] font-bold uppercase tracking-wider text-slate-400">
        <div className="h-px flex-1 bg-slate-200" />
        <span>or use email</span>
        <div className="h-px flex-1 bg-slate-200" />
      </div>
    </div>
  );
}
