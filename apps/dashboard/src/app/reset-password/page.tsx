"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { AlertCircle, Check, Lock } from "lucide-react";

/**
 * Landing page of the Supabase password-reset email. Supabase puts a one-time recovery
 * token in the URL fragment (#access_token=...&type=recovery); the fragment never reaches
 * the server, so it is read here and sent once to /api/auth/update-password.
 */
export default function ResetPasswordPage() {
  const [accessToken, setAccessToken] = useState<string | null>(null);
  const [linkError, setLinkError] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    const timer = setTimeout(() => {
      if (params.get("error_description")) {
        setLinkError(params.get("error_description"));
      } else if (params.get("type") === "recovery" && params.get("access_token")) {
        setAccessToken(params.get("access_token"));
      } else {
        setLinkError("This page only works from the link in a password reset email.");
      }
    }, 0);
    // Keep the token out of the address bar and browser history.
    window.history.replaceState(null, "", window.location.pathname);
    return () => clearTimeout(timer);
  }, []);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (password.length < 6) return setError("Password must be at least 6 characters long.");
    if (password !== confirmPassword) return setError("Passwords do not match.");
    setIsSubmitting(true);
    try {
      const res = await fetch("/api/auth/update-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ access_token: accessToken, password }),
      });
      const data = await res.json();
      if (!res.ok || !data.success) throw new Error(data.message || "Could not update the password.");
      setDone(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not update the password.");
    } finally {
      setIsSubmitting(false);
    }
  };

  const inputClass =
    "w-full pl-10 pr-4 py-3 text-sm bg-slate-50 focus:bg-white border border-slate-200 rounded-2xl focus:outline-none focus:ring-2 focus:ring-slate-900 text-slate-900";

  return (
    <div className="min-h-screen bg-slate-50 flex items-center justify-center px-4">
      <div className="w-full max-w-md bg-white rounded-3xl shadow-[0_20px_60px_rgba(15,23,42,0.08)] border border-slate-200/90 p-8">
        <h1 className="text-2xl font-black text-slate-950 tracking-tight mb-1">Set a new password</h1>
        <p className="text-sm text-slate-500 mb-6">Choose a new password for your Callwise AI account.</p>

        {(linkError || error) && (
          <div className="mb-4 p-3 rounded-2xl bg-rose-50 border border-rose-200 flex items-start gap-2.5 text-xs text-rose-800">
            <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
            <span>{linkError || error}</span>
          </div>
        )}

        {done ? (
          <div className="p-3 rounded-2xl bg-emerald-50 border border-emerald-200 flex items-start gap-2.5 text-xs text-emerald-800">
            <Check className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
            <span>
              Password updated.{" "}
              <Link href="/login" className="font-bold underline">
                Log in
              </Link>{" "}
              with your new password.
            </span>
          </div>
        ) : accessToken ? (
          <form onSubmit={submit} className="space-y-3.5">
            {[
              { value: password, set: setPassword, label: "New password" },
              { value: confirmPassword, set: setConfirmPassword, label: "Confirm new password" },
            ].map((f) => (
              <div key={f.label}>
                <label className="block text-xs font-bold text-slate-700 uppercase tracking-wider mb-1">{f.label}</label>
                <div className="relative">
                  <Lock className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
                  <input
                    type="password"
                    required
                    autoComplete="new-password"
                    value={f.value}
                    onChange={(e) => f.set(e.target.value)}
                    className={inputClass}
                  />
                </div>
              </div>
            ))}
            <button
              type="submit"
              disabled={isSubmitting}
              className="w-full mt-2 bg-slate-950 hover:bg-slate-900 text-white font-black py-3.5 rounded-full text-xs uppercase tracking-wider disabled:opacity-70 cursor-pointer"
            >
              {isSubmitting ? "Saving…" : "Save new password"}
            </button>
          </form>
        ) : (
          linkError && (
            <Link href="/login" className="text-sm font-bold text-slate-950 underline">
              Back to log in
            </Link>
          )
        )}
      </div>
    </div>
  );
}
