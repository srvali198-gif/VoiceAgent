"use client";

import React, { useState, useEffect, useRef } from "react";
import {
  PhoneCall,
  CheckCircle2,
  AlertCircle,
  Loader2,
  ShieldCheck,
  Sparkles,
  Volume2,
  Globe2,
  User,
} from "lucide-react";

export type DemoUIState =
  | "enter_phone_number"
  | "validating_number"
  | "consent_confirmation"
  | "demo_request_submitted"
  | "call_being_initiated"
  | "phone_ringing"
  | "call_connected"
  | "demo_completed"
  | "no_answer_or_failed"
  | "demo_unavailable";

interface LiveOutboundDemoSectionProps {
  onOpenSimulator?: () => void;
}

const DEMO_STATUS_STEPS: { key: DemoUIState; label: string }[] = [
  { key: "enter_phone_number", label: "Enter phone number" },
  { key: "validating_number", label: "Validating number" },
  { key: "consent_confirmation", label: "Consent confirmation" },
  { key: "demo_request_submitted", label: "Demo request submitted" },
  { key: "call_being_initiated", label: "Call being initiated" },
  { key: "phone_ringing", label: "Phone ringing" },
  { key: "call_connected", label: "Call connected" },
  { key: "demo_completed", label: "Demo completed" },
];

export default function LiveOutboundDemoSection({
  onOpenSimulator,
}: LiveOutboundDemoSectionProps) {
  const [countryCode, setCountryCode] = useState("+91");
  const [phoneNumber, setPhoneNumber] = useState("");
  const [visitorName, setVisitorName] = useState("");
  const [preferredLanguage, setPreferredLanguage] = useState<
    "en-IN" | "te-IN" | "tenglish"
  >("en-IN");
  const [consentGranted, setConsentGranted] = useState(false);
  const [challengeToken, setChallengeToken] = useState<string | null>(null);
  const [uiState, setUiState] = useState<DemoUIState>("enter_phone_number");
  const [statusMessage, setStatusMessage] = useState<string>(
    "Enter your mobile number and Maya will call your phone live."
  );
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [demoRequestId, setDemoRequestId] = useState<string | null>(null);
  const [maskedPhone, setMaskedPhone] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const pollTimerRef = useRef<NodeJS.Timeout | null>(null);

  useEffect(() => {
    let active = true;
    fetch("/api/demo/config")
      .then((r) => r.json())
      .then((res) => {
        if (!active) return;
        if (res?.data?.challenge_token) {
          setChallengeToken(res.data.challenge_token);
        }
      })
      .catch(() => {});
    return () => {
      active = false;
      if (pollTimerRef.current) clearInterval(pollTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!demoRequestId) return;
    if (
      uiState === "demo_completed" ||
      uiState === "no_answer_or_failed" ||
      uiState === "demo_unavailable"
    ) {
      if (pollTimerRef.current) clearInterval(pollTimerRef.current);
      return;
    }

    pollTimerRef.current = setInterval(async () => {
      try {
        const res = await fetch(
          `/api/demo/outbound-call/${encodeURIComponent(demoRequestId)}/status`
        );
        if (!res.ok) return;
        const body = await res.json();
        const d = body?.data;
        if (d?.ui_state) {
          setUiState(d.ui_state as DemoUIState);
          if (d.message) setStatusMessage(d.message);
        }
      } catch {}
    }, 3000);

    return () => {
      if (pollTimerRef.current) clearInterval(pollTimerRef.current);
    };
  }, [demoRequestId, uiState]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isSubmitting) return;
    setErrorMessage(null);

    const digits = phoneNumber.replace(/\D/g, "");
    setUiState("validating_number");
    if (digits.length !== 10 || !/^[6-9]\d{9}$/.test(digits)) {
      setErrorMessage(
        "Please enter a valid 10-digit Indian mobile number starting with 6, 7, 8, or 9."
      );
      setUiState("enter_phone_number");
      return;
    }

    setUiState("consent_confirmation");
    if (!consentGranted) {
      setErrorMessage(
        "Please confirm consent to receive one automated AI demonstration call."
      );
      return;
    }

    setIsSubmitting(true);
    setUiState("demo_request_submitted");
    setStatusMessage("Submitting your live AI outbound call request...");

    const idempotencyKey = `${digits}_${Math.floor(Date.now() / 15000)}`;

    try {
      const res = await fetch("/api/demo/outbound-call", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          phone_number: digits,
          country_code: countryCode,
          visitor_name: visitorName.trim() || undefined,
          preferred_language: preferredLanguage,
          consent_granted: consentGranted,
          challenge_token: challengeToken || undefined,
          idempotency_key: idempotencyKey,
        }),
      });

      const body = await res.json();
      if (!res.ok || body?.success === false) {
        const errTxt =
          body?.detail ||
          body?.message ||
          "Could not initiate the demo call. Please check your number and try again.";
        setErrorMessage(errTxt);
        setUiState("no_answer_or_failed");
        setIsSubmitting(false);
        return;
      }

      const data = body.data;
      setDemoRequestId(data.demo_request_id);
      setMaskedPhone(data.masked_phone);
      setUiState((data.ui_state as DemoUIState) || "call_being_initiated");
      setStatusMessage(
        data.message || "Maya is initiating your outbound demo call..."
      );
    } catch {
      setErrorMessage(
        "Network error while submitting demo request. Please try again."
      );
      setUiState("no_answer_or_failed");
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <section
      id="live-outbound-ai-demo"
      className="relative py-20 px-4 sm:px-6 lg:px-8 bg-gradient-to-b from-[#FFFDF9] via-[#FFF8EC] to-[#FFFFFF] border-y border-amber-200/60"
    >
      <div className="max-w-6xl mx-auto">
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-10 items-center">
          {/* Left Column: Investor Value Proposition & Real-Time Call Status */}
          <div className="lg:col-span-6 space-y-6">
            <div className="inline-flex items-center gap-2 px-3.5 py-1.5 rounded-full bg-amber-100/90 border border-amber-300/70 text-amber-950 text-xs font-semibold tracking-wide uppercase">
              <Sparkles className="w-3.5 h-3.5 text-amber-700" />
              Try a Live AI Outbound Call
            </div>

            <h2 className="text-3xl sm:text-4xl lg:text-5xl font-bold tracking-tight text-neutral-900 leading-tight">
              Experience AI That Calls You
            </h2>

            <p className="text-base sm:text-lg text-neutral-700 leading-relaxed">
              See how Callwise&apos;s AI receptionist makes natural outbound calls,
              answers questions, and handles real conversations in English and
              Telugu.
            </p>

            {/* Live Call Lifecycle Progression Card */}
            <div className="rounded-2xl bg-white/90 border border-neutral-200/80 p-5 shadow-sm space-y-4">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold uppercase tracking-wider text-neutral-500">
                  Live Telephony Status
                </span>
                {maskedPhone && (
                  <span className="text-xs font-mono px-2.5 py-0.5 rounded-md bg-neutral-100 text-neutral-700">
                    Recipient: {maskedPhone}
                  </span>
                )}
              </div>

              <div className="flex items-start gap-3 p-3.5 rounded-xl bg-neutral-50 border border-neutral-200/70">
                {uiState === "demo_unavailable" ||
                uiState === "no_answer_or_failed" ? (
                  <AlertCircle className="w-5 h-5 text-amber-600 shrink-0 mt-0.5" />
                ) : uiState === "demo_completed" ||
                  uiState === "call_connected" ? (
                  <CheckCircle2 className="w-5 h-5 text-emerald-600 shrink-0 mt-0.5" />
                ) : uiState === "enter_phone_number" ? (
                  <PhoneCall className="w-5 h-5 text-neutral-600 shrink-0 mt-0.5" />
                ) : (
                  <Loader2 className="w-5 h-5 text-amber-600 animate-spin shrink-0 mt-0.5" />
                )}
                <div className="space-y-1">
                  <div className="text-sm font-semibold text-neutral-900 capitalize">
                    {uiState.replace(/_/g, " ")}
                  </div>
                  <p className="text-xs sm:text-sm text-neutral-600 leading-relaxed">
                    {statusMessage}
                  </p>
                </div>
              </div>

              {/* Step Pills */}
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 pt-1">
                {DEMO_STATUS_STEPS.map((step) => {
                  const isCurrent = uiState === step.key;
                  return (
                    <div
                      key={step.key}
                      className={`px-2.5 py-1.5 rounded-lg text-[11px] font-medium border transition-colors ${
                        isCurrent
                          ? "bg-neutral-900 text-white border-neutral-900"
                          : "bg-neutral-50/70 text-neutral-500 border-neutral-200/60"
                      }`}
                    >
                      {step.label}
                    </div>
                  );
                })}
              </div>

              {(uiState === "demo_unavailable" ||
                uiState === "no_answer_or_failed") &&
                onOpenSimulator && (
                  <div className="pt-2">
                    <button
                      type="button"
                      onClick={onOpenSimulator}
                      className="inline-flex items-center gap-2 text-xs font-semibold text-amber-900 bg-amber-100 hover:bg-amber-200/80 px-3.5 py-2 rounded-lg transition"
                    >
                      <Volume2 className="w-4 h-4" />
                      Launch Interactive Browser Voice Simulator Instead
                    </button>
                  </div>
                )}
            </div>
          </div>

          {/* Right Column: Interactive Outbound Call Request Form */}
          <div className="lg:col-span-6">
            <div className="rounded-3xl bg-white border border-neutral-200/90 shadow-xl shadow-amber-900/5 p-6 sm:p-8">
              <div className="flex items-center justify-between mb-6">
                <div>
                  <h3 className="text-xl font-bold text-neutral-900">
                    Try a Live AI Outbound Call
                  </h3>
                  <p className="text-xs text-neutral-500 mt-0.5">
                    Maya will call you from +91-40-4189-3649 (180s max demo)
                  </p>
                </div>
                <div className="w-10 h-10 rounded-2xl bg-amber-100 flex items-center justify-center text-amber-800">
                  <PhoneCall className="w-5 h-5" />
                </div>
              </div>

              <form onSubmit={handleSubmit} className="space-y-4">
                {/* 1. Phone Number with Country Selector */}
                <div>
                  <label className="block text-xs font-semibold uppercase tracking-wider text-neutral-700 mb-1.5">
                    Mobile Phone Number *
                  </label>
                  <div className="flex gap-2">
                    <select
                      aria-label="Country Code"
                      value={countryCode}
                      onChange={(e) => setCountryCode(e.target.value)}
                      className="px-3 py-3 rounded-xl border border-neutral-300 bg-neutral-50 text-sm font-medium text-neutral-900 focus:outline-none focus:ring-2 focus:ring-neutral-900"
                    >
                      <option value="+91">🇮🇳 +91 (IN)</option>
                    </select>
                    <input
                      type="tel"
                      required
                      maxLength={10}
                      placeholder="98765 43210"
                      value={phoneNumber}
                      onChange={(e) =>
                        setPhoneNumber(e.target.value.replace(/[^\d]/g, ""))
                      }
                      className="flex-1 px-4 py-3 rounded-xl border border-neutral-300 text-sm text-neutral-900 placeholder:text-neutral-400 focus:outline-none focus:ring-2 focus:ring-neutral-900"
                    />
                  </div>
                </div>

                {/* 2. Optional Visitor Name */}
                <div>
                  <label className="block text-xs font-semibold uppercase tracking-wider text-neutral-700 mb-1.5">
                    Your Name (Optional)
                  </label>
                  <div className="relative">
                    <User className="w-4 h-4 text-neutral-400 absolute left-3.5 top-3.5" />
                    <input
                      type="text"
                      maxLength={60}
                      placeholder="e.g., Rohan Sharma"
                      value={visitorName}
                      onChange={(e) => setVisitorName(e.target.value)}
                      className="w-full pl-10 pr-4 py-3 rounded-xl border border-neutral-300 text-sm text-neutral-900 placeholder:text-neutral-400 focus:outline-none focus:ring-2 focus:ring-neutral-900"
                    />
                  </div>
                </div>

                {/* 3. Preferred Demo Language */}
                <div>
                  <label className="block text-xs font-semibold uppercase tracking-wider text-neutral-700 mb-1.5">
                    Preferred Conversation Language
                  </label>
                  <div className="grid grid-cols-3 gap-2">
                    {[
                      { code: "en-IN", label: "English" },
                      { code: "te-IN", label: "Telugu (తెలుగు)" },
                      { code: "tenglish", label: "Tenglish" },
                    ].map((lang) => (
                      <button
                        key={lang.code}
                        type="button"
                        onClick={() =>
                          setPreferredLanguage(
                            lang.code as "en-IN" | "te-IN" | "tenglish"
                          )
                        }
                        className={`py-2.5 px-3 rounded-xl text-xs font-semibold border transition flex items-center justify-center gap-1.5 ${
                          preferredLanguage === lang.code
                            ? "bg-neutral-900 text-white border-neutral-900"
                            : "bg-neutral-50 text-neutral-700 border-neutral-200 hover:bg-neutral-100"
                        }`}
                      >
                        <Globe2 className="w-3.5 h-3.5" />
                        {lang.label}
                      </button>
                    ))}
                  </div>
                </div>

                {/* 4. Explicit Consent Checkbox */}
                <label className="flex items-start gap-3 p-3.5 rounded-xl bg-neutral-50 border border-neutral-200/80 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={consentGranted}
                    onChange={(e) => setConsentGranted(e.target.checked)}
                    className="mt-0.5 w-4 h-4 rounded border-neutral-300 text-neutral-900 focus:ring-neutral-900"
                  />
                  <span className="text-xs text-neutral-700 leading-relaxed">
                    I agree to receive one automated AI demonstration call from
                    Callwise at the phone number provided.
                  </span>
                </label>

                {errorMessage && (
                  <div className="p-3 rounded-xl bg-red-50 border border-red-200 text-xs text-red-700 flex items-center gap-2">
                    <AlertCircle className="w-4 h-4 shrink-0" />
                    <span>{errorMessage}</span>
                  </div>
                )}

                <button
                  type="submit"
                  disabled={isSubmitting}
                  className="w-full py-3.5 px-6 rounded-xl bg-neutral-900 hover:bg-neutral-800 disabled:opacity-60 text-white font-semibold text-sm shadow-md transition flex items-center justify-center gap-2 cursor-pointer"
                >
                  {isSubmitting ? (
                    <>
                      <Loader2 className="w-4 h-4 animate-spin" />
                      Initiating Call...
                    </>
                  ) : (
                    <>
                      <PhoneCall className="w-4 h-4" />
                      Call Me Now
                    </>
                  )}
                </button>

                <div className="flex items-center justify-center gap-1.5 text-[11px] text-neutral-500 pt-1">
                  <ShieldCheck className="w-3.5 h-3.5 text-emerald-600" />
                  <span>
                    Single-call guarantee • Zero spam • Masked privacy logging
                  </span>
                </div>
              </form>
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}

