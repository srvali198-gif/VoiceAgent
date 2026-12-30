"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import { authApi } from "@/lib/api/authApi";
import { DEMO_LOGIN, DEMO_FILL_ENABLED, makeDemoSignupData } from "@/lib/demoSignupData";
import GoogleSignInButton from "@/components/aeline/GoogleSignInButton";
import {
  Sparkles,
  UserPlus,
  LogIn,
  Mail,
  Lock,
  User,
  Building2,
  ArrowRight,
  Eye,
  EyeOff,
  AlertCircle,
  Check,
  ShieldCheck,
  Zap,
  PhoneCall,
  Globe,
  ArrowLeft,
  Bot,
} from "lucide-react";

interface AuthPageClientProps {
  initialMode: "login" | "signup" | "signin";
  initialError?: string;
}

export default function AuthPageClient({ initialMode, initialError }: AuthPageClientProps) {
  const router = useRouter();
  const { login, refreshUser } = useAuth();
  const normalizedInitial =
    initialMode === "login" || initialMode === "signin" ? "login" : "signup";
  const [mode, setMode] = useState<"login" | "signup">(normalizedInitial);
  const [step, setStep] = useState<1 | 2>(1);

  // Form states
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [fullName, setFullName] = useState("");
  const [workspaceName, setWorkspaceName] = useState("");
  const [agentUseCase, setAgentUseCase] = useState("Customer Support & Inquiries (E-commerce / Retail)");
  const [primaryLanguage, setPrimaryLanguage] = useState("Hindi + English (Hinglish)");
  const [agreeTerms, setAgreeTerms] = useState(false);
  const [rememberMe, setRememberMe] = useState(true);

  // UI state
  const [showPassword, setShowPassword] = useState(false);
  const [showConfirmPassword, setShowConfirmPassword] = useState(false);
  // Google sign-in failures come back as /login?auth_error=<message> (read by the page).
  const [errorMessage, setErrorMessage] = useState<string | null>(initialError ? initialError.slice(0, 200) : null);
  useEffect(() => {
    // Drop ?auth_error from the address bar so a reload does not show it again.
    if (initialError) window.history.replaceState(null, "", window.location.pathname);
  }, [initialError]);
  const [noticeMessage, setNoticeMessage] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  // Password strength calculation
  const getPasswordStrength = (pass: string) => {
    if (!pass) return { score: 0, label: "Empty", color: "bg-slate-200" };
    if (pass.length < 6) return { score: 1, label: "Weak", color: "bg-rose-500" };
    if (pass.length < 10) return { score: 2, label: "Moderate", color: "bg-amber-500" };
    return { score: 3, label: "Strong", color: "bg-emerald-500" };
  };

  const passwordStrength = getPasswordStrength(password);

  const handleAuthSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    setNoticeMessage(null);

    if (!email.trim()) {
      setErrorMessage("Please enter a valid work email address.");
      return;
    }

    if (!password) {
      setErrorMessage("Please enter a secure password.");
      return;
    }

    if (mode === "login") {
      setIsSubmitting(true);
      login(email.trim(), password)
        .then(() => {
          setIsSubmitting(false);
          router.push("/dashboard");
        })
        .catch((err: unknown) => {
          setIsSubmitting(false);
          const errObj = err as { message?: string };
          setErrorMessage(errObj?.message || "Authentication failed. Please verify credentials.");
        });
      return;
    }

    // SIGN UP FLOW (New user)
    if (mode === "signup") {
      if (!fullName.trim()) {
        setErrorMessage("Please enter your full name.");
        return;
      }

      if (password.length < 6) {
        setErrorMessage("Password must be at least 6 characters long.");
        return;
      }

      if (password !== confirmPassword) {
        setErrorMessage("Passwords do not match. Please verify both fields.");
        return;
      }

      if (!agreeTerms) {
        setErrorMessage("Please accept the Terms of Service & Privacy Policy.");
        return;
      }

      setIsSubmitting(true);
      authApi
        .signup({
          email,
          password,
          fullName,
          workspaceName,
          agentUseCase,
          primaryLanguage,
        })
        .then(async (result) => {
          if (result.session) {
            await refreshUser();
            setIsSubmitting(false);
            router.push("/dashboard");
            return;
          }
          // "Confirm email" is on: the account exists once the emailed link is opened.
          setIsSubmitting(false);
          setPassword("");
          setConfirmPassword("");
          setMode("login");
          setNoticeMessage(result.message || "Check your inbox for a confirmation link, then log in.");
        })
        .catch((err: unknown) => {
          setIsSubmitting(false);
          const errObj = err as { message?: string };
          setErrorMessage(errObj?.message || "Registration failed. Please try again.");
        });
    }
  };

  // Test helper for the sign-up form (see makeDemoSignupData): shows the generated password.
  const handleDemoSignupFill = () => {
    if (DEMO_LOGIN) {
      // Demo test account configured at build time: always log in with it.
      setMode("login");
      setEmail(DEMO_LOGIN.email);
      setPassword(DEMO_LOGIN.password);
      setShowPassword(false);
      setErrorMessage(null);
      setNoticeMessage(null);
      return;
    }
    const demo = makeDemoSignupData();
    setFullName(demo.fullName);
    setEmail(demo.email);
    setWorkspaceName(demo.workspaceName);
    setAgentUseCase(demo.agentUseCase);
    setPrimaryLanguage(demo.primaryLanguage);
    setPassword(demo.password);
    setConfirmPassword(demo.password);
    setShowPassword(true);
    setShowConfirmPassword(true);
    setAgreeTerms(true);
    setErrorMessage(null);
  };

  const handleForgotPassword = () => {
    setErrorMessage(null);
    setNoticeMessage(null);
    if (!email.trim()) {
      setErrorMessage("Please type your email above first to receive reset instructions.");
      return;
    }
    authApi
      .recoverPassword(email)
      .then((message) => setNoticeMessage(message))
      .catch((err: unknown) => {
        const errObj = err as { message?: string };
        setErrorMessage(errObj?.message || "Could not send the reset email. Please try again.");
      });
  };

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col justify-between selection:bg-[#FFD9A0]/60 selection:text-black">
      {/* Top Header Bar */}
      <header className="w-full max-w-7xl mx-auto px-4 sm:px-6 py-6 flex items-center justify-between">
        <Link
          href="/"
          className="inline-flex items-center gap-2 text-xs font-bold text-slate-600 hover:text-slate-950 transition-colors uppercase tracking-wider group"
        >
          <ArrowLeft className="w-4 h-4 transition-transform group-hover:-translate-x-1" />
          <span>Back to Home</span>
        </Link>

        {/* Brand Logo */}
        <Link href="/" className="flex items-center gap-2">
          <div className="w-8 h-8 rounded-full bg-slate-950 text-white flex items-center justify-center font-black text-sm">
            S
          </div>
          <span className="font-sans font-black text-xl tracking-tight text-slate-950">
            Callwise<span className="text-[#84cc16]">.in</span>
          </span>
        </Link>
      </header>

      {/* Main Center Container */}
      <main className="w-full max-w-6xl mx-auto px-4 sm:px-6 py-6 sm:py-10 grid grid-cols-1 lg:grid-cols-12 gap-8 items-center flex-1">
        {/* Left Side: Auth Form Box (7 cols) */}
        <div className="lg:col-span-7 w-full max-w-lg mx-auto bg-white rounded-3xl sm:rounded-[36px] shadow-[0_20px_60px_rgba(15,23,42,0.08)] border border-slate-200/90 p-6 sm:p-10 relative overflow-hidden">
          {/* Specular sheen */}
          <div className="pointer-events-none absolute inset-x-8 top-0 h-[1.5px] bg-gradient-to-r from-transparent via-slate-300 to-transparent opacity-80" />

          {/* Mode Switcher Tabs */}
          <div className="flex items-center justify-center mb-6">
            <div className="flex p-1 bg-slate-100 rounded-full border border-slate-200/80">
              <button
                type="button"
                onClick={() => {
                  setMode("login");
                  setErrorMessage(null);
                  setNoticeMessage(null);
                }}
                className={`px-5 py-2 rounded-full text-xs font-bold uppercase tracking-wider transition-all duration-200 cursor-pointer flex items-center gap-1.5 ${
                  mode === "login"
                    ? "bg-slate-950 text-white shadow-xs"
                    : "text-slate-600 hover:text-slate-950"
                }`}
              >
                <LogIn className="w-3.5 h-3.5" />
                <span>Log In</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setMode("signup");
                  setErrorMessage(null);
                  setNoticeMessage(null);
                }}
                className={`px-5 py-2 rounded-full text-xs font-bold uppercase tracking-wider transition-all duration-200 cursor-pointer flex items-center gap-1.5 ${
                  mode === "signup"
                    ? "bg-slate-950 text-white shadow-xs"
                    : "text-slate-600 hover:text-slate-950"
                }`}
              >
                <UserPlus className="w-3.5 h-3.5 text-[#cdfb56]" />
                <span>Sign Up Free</span>
              </button>
            </div>
          </div>

          {/* Form Header */}
          <div className="mb-6 text-center">
            <div className="inline-flex items-center gap-1.5 text-[10px] font-bold text-slate-900 bg-[#cdfb56]/40 border border-[#cdfb56] px-2.5 py-0.5 rounded-full uppercase tracking-wider mb-2.5 shadow-2xs">
              {mode === "login" ? (
                <>
                  <Sparkles className="w-3 h-3 text-[#0a3d1b]" />
                  <span>Welcome Back</span>
                </>
              ) : (
                <>
                  <UserPlus className="w-3 h-3 text-[#0a3d1b]" />
                  <span>New User Registration</span>
                </>
              )}
            </div>
            <h1 className="text-2xl sm:text-3xl font-black text-slate-950 tracking-tight">
              {mode === "login" ? "Log in to Callwise AI" : "Create Your Free Account"}
            </h1>
            <p className="text-xs sm:text-sm text-slate-500 mt-1 max-w-sm mx-auto">
              {mode === "login"
                ? "Access your live AI agent call center, active telephony lines, and telemetry."
                : "Deploy an autonomous AI call center in minutes for hospitals, e-commerce, institutes & enterprises."}
            </p>
          </div>

          {/* Feedback messages */}
          {errorMessage && (
            <div className="mb-4 p-3 rounded-2xl bg-rose-50 border border-rose-200 flex items-start gap-2.5 text-xs text-rose-800 animate-in fade-in">
              <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
              <span>{errorMessage}</span>
            </div>
          )}

          {noticeMessage && (
            <div className="mb-4 p-3 rounded-2xl bg-blue-50 border border-blue-200 flex items-start gap-2.5 text-xs text-blue-800 animate-in fade-in">
              <Check className="w-4 h-4 text-blue-600 shrink-0 mt-0.5" />
              <span>{noticeMessage}</span>
            </div>
          )}

          {/* Form */}
          <GoogleSignInButton mode={mode} workspaceName={workspaceName} />

          <form onSubmit={handleAuthSubmit} className="space-y-3.5">
            {/* Full Name in Sign Up */}
            {mode === "signup" && (
              <div>
                <label className="block text-xs font-bold text-slate-700 uppercase tracking-wider mb-1">
                  Full Name <span className="text-rose-500">*</span>
                </label>
                <div className="relative">
                  <User className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
                  <input
                    type="text"
                    required
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                    placeholder="e.g. Dr. Priya Sen"
                    className="w-full pl-10 pr-4 py-2.5 sm:py-3 text-xs sm:text-sm bg-slate-50 hover:bg-slate-100/70 focus:bg-white border border-slate-200 rounded-2xl focus:outline-none focus:ring-2 focus:ring-slate-900 text-slate-900 placeholder-slate-400 transition-all"
                  />
                </div>
              </div>
            )}

            {/* Email */}
            <div>
              <label className="block text-xs font-bold text-slate-700 uppercase tracking-wider mb-1">
                Work Email <span className="text-rose-500">*</span>
              </label>
              <div className="relative">
                <Mail className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="name@company.com or support@hospital.org"
                  className="w-full pl-10 pr-4 py-2.5 sm:py-3 text-xs sm:text-sm bg-slate-50 hover:bg-slate-100/70 focus:bg-white border border-slate-200 rounded-2xl focus:outline-none focus:ring-2 focus:ring-slate-900 text-slate-900 placeholder-slate-400 transition-all"
                />
              </div>
            </div>

            {/* Company / Workplace in Sign Up */}
            {mode === "signup" && (
              <div>
                <label className="block text-xs font-bold text-slate-700 uppercase tracking-wider mb-1">
                  Company or Workplace Name
                </label>
                <div className="relative">
                  <Building2 className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
                  <input
                    type="text"
                    value={workspaceName}
                    onChange={(e) => setWorkspaceName(e.target.value)}
                    placeholder="e.g. Metro Care Hospital, QuickCart Retail, Apex Institute"
                    className="w-full pl-10 pr-4 py-2.5 sm:py-3 text-xs sm:text-sm bg-slate-50 hover:bg-slate-100/70 focus:bg-white border border-slate-200 rounded-2xl focus:outline-none focus:ring-2 focus:ring-slate-900 text-slate-900 placeholder-slate-400 transition-all"
                  />
                </div>
              </div>
            )}

            {/* Password */}
            <div>
              <div className="flex items-center justify-between mb-1">
                <label className="block text-xs font-bold text-slate-700 uppercase tracking-wider">
                  {mode === "signup" ? "Create Password" : "Password"}{" "}
                  <span className="text-rose-500">*</span>
                </label>
                {mode === "login" && (
                  <button
                    type="button"
                    onClick={handleForgotPassword}
                    className="text-[11px] text-[#0284c7] hover:underline font-semibold cursor-pointer"
                  >
                    Forgot Password?
                  </button>
                )}
              </div>
              <div className="relative">
                <Lock className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
                <input
                  type={showPassword ? "text" : "password"}
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••••••"
                  className="w-full pl-10 pr-10 py-2.5 sm:py-3 text-xs sm:text-sm bg-slate-50 hover:bg-slate-100/70 focus:bg-white border border-slate-200 rounded-2xl focus:outline-none focus:ring-2 focus:ring-slate-900 text-slate-900 placeholder-slate-400 transition-all"
                />
                <button
                  type="button"
                  onClick={() => setShowPassword(!showPassword)}
                  className="absolute right-3.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-700 cursor-pointer"
                  aria-label={showPassword ? "Hide password" : "Show password"}
                >
                  {showPassword ? <EyeOff className="w-4 h-4" /> : <Eye className="w-4 h-4" />}
                </button>
              </div>

              {/* Password strength meter in signup */}
              {mode === "signup" && password.length > 0 && (
                <div className="mt-1.5 flex items-center gap-2">
                  <div className="flex-1 h-1 bg-slate-100 rounded-full overflow-hidden flex gap-1">
                    <div
                      className={`h-full flex-1 rounded-full transition-all ${
                        passwordStrength.score >= 1 ? passwordStrength.color : "bg-slate-200"
                      }`}
                    />
                    <div
                      className={`h-full flex-1 rounded-full transition-all ${
                        passwordStrength.score >= 2 ? passwordStrength.color : "bg-slate-200"
                      }`}
                    />
                    <div
                      className={`h-full flex-1 rounded-full transition-all ${
                        passwordStrength.score >= 3 ? passwordStrength.color : "bg-slate-200"
                      }`}
                    />
                  </div>
                  <span className="text-[10px] font-semibold text-slate-500">
                    {passwordStrength.label}
                  </span>
                </div>
              )}
            </div>

            {/* Confirm Password in Sign Up */}
            {mode === "signup" && (
              <div>
                <label className="block text-xs font-bold text-slate-700 uppercase tracking-wider mb-1">
                  Confirm Password <span className="text-rose-500">*</span>
                </label>
                <div className="relative">
                  <Lock className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
                  <input
                    type={showConfirmPassword ? "text" : "password"}
                    required
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}
                    placeholder="••••••••••••"
                    className="w-full pl-10 pr-10 py-2.5 sm:py-3 text-xs sm:text-sm bg-slate-50 hover:bg-slate-100/70 focus:bg-white border border-slate-200 rounded-2xl focus:outline-none focus:ring-2 focus:ring-slate-900 text-slate-900 placeholder-slate-400 transition-all"
                  />
                  <button
                    type="button"
                    onClick={() => setShowConfirmPassword(!showConfirmPassword)}
                    className="absolute right-3.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-700 cursor-pointer"
                    aria-label={showConfirmPassword ? "Hide password" : "Show password"}
                  >
                    {showConfirmPassword ? (
                      <EyeOff className="w-4 h-4" />
                    ) : (
                      <Eye className="w-4 h-4" />
                    )}
                  </button>
                </div>
                {confirmPassword && password !== confirmPassword && (
                  <p className="text-[10.5px] text-rose-600 mt-1">Passwords do not match.</p>
                )}
              </div>
            )}

            {/* Checkbox */}
            {mode === "login" ? (
              <div className="flex items-center justify-between text-xs text-slate-600 pt-0.5">
                <label className="flex items-center gap-2 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={rememberMe}
                    onChange={(e) => setRememberMe(e.target.checked)}
                    className="rounded border-slate-300 text-slate-950 focus:ring-slate-950 w-3.5 h-3.5"
                  />
                  <span>Remember me for 30 days</span>
                </label>
              </div>
            ) : (
              <div className="pt-0.5">
                <label className="flex items-start gap-2 cursor-pointer select-none text-[11px] text-slate-600">
                  <input
                    type="checkbox"
                    checked={agreeTerms}
                    onChange={(e) => setAgreeTerms(e.target.checked)}
                    className="rounded border-slate-300 text-slate-950 focus:ring-slate-950 w-3.5 h-3.5 mt-0.5 shrink-0"
                  />
                  <span>
                    I agree to the{" "}
                    <a href="/terms" target="_blank" rel="noopener" className="text-slate-900 font-semibold underline">Terms of Service</a>{" "}
                    and{" "}
                    <a href="/privacy" target="_blank" rel="noopener" className="text-slate-900 font-semibold underline">Privacy Policy</a>
                    .
                  </span>
                </label>
              </div>
            )}

            {/* Submit */}
            <button
              type="submit"
              disabled={isSubmitting}
              className="w-full mt-2 bg-slate-950 hover:bg-slate-900 text-white font-black py-3 sm:py-3.5 rounded-full text-xs uppercase tracking-wider transition-all duration-200 flex items-center justify-center gap-2 shadow-sm hover:scale-[1.01] active:scale-98 cursor-pointer disabled:opacity-70"
            >
              {isSubmitting ? (
                <div className="w-4 h-4 border-2 border-white/30 border-t-white rounded-full animate-spin" />
              ) : (
                <>
                  <span>
                    {mode === "login"
                      ? "LOG IN TO DASHBOARD"
                      : "CREATE ACCOUNT & LAUNCH"}
                  </span>
                  <ArrowRight className="w-3.5 h-3.5 text-[#cdfb56]" />
                </>
              )}
            </button>

            {/* Switch Mode Prompt */}
            <div className="pt-2 text-center text-xs text-slate-500">
              {mode === "login" ? (
                <p>
                  Don&apos;t have an account?{" "}
                  <button
                    type="button"
                    onClick={() => {
                      setMode("signup");
                      setErrorMessage(null);
                      setNoticeMessage(null);
                    }}
                    className="text-slate-950 font-bold hover:underline cursor-pointer ml-1"
                  >
                    Sign up for free
                  </button>
                </p>
              ) : (
                <p>
                  Already have an account?{" "}
                  <button
                    type="button"
                    onClick={() => {
                      setMode("login");
                      setErrorMessage(null);
                      setNoticeMessage(null);
                    }}
                    className="text-slate-950 font-bold hover:underline cursor-pointer ml-1"
                  >
                    Log in
                  </button>
                </p>
              )}
            </div>


            {/* Test helper: demo login when configured at build time, else sign-up test data */}
            {DEMO_FILL_ENABLED && (mode === "signup" || DEMO_LOGIN) && (
              <div className="pt-1 text-center">
                <button
                  type="button"
                  onClick={handleDemoSignupFill}
                  className="text-[11px] text-slate-500 hover:text-slate-900 font-medium underline underline-offset-2 cursor-pointer transition-colors"
                >
                  {DEMO_LOGIN ? "Fill with demo account login" : "Fill with demo workplace registration data"}
                </button>
              </div>
            )}
          </form>
        </div>

        {/* Right Side: Feature Highlight Showcase (5 cols, Desktop) */}
        <div className="lg:col-span-5 hidden lg:flex flex-col gap-6 pl-4">
          <div className="p-8 rounded-[36px] bg-white border border-slate-200/90 shadow-sm relative overflow-hidden">
            <div className="inline-flex items-center gap-1.5 text-[10px] font-bold text-[#0a3d1b] bg-[#cdfb56] px-3 py-1 rounded-full uppercase tracking-wider mb-4 shadow-2xs">
              <Sparkles className="w-3 h-3 text-[#0a3d1b]" />
              <span>Autonomous AI Call Center</span>
            </div>

            <h2 className="text-2xl font-black text-slate-950 tracking-tight leading-snug mb-3">
              Replace Costly Call Centers with 24/7 AI Voice Agents.
            </h2>
            <p className="text-xs sm:text-sm text-slate-600 leading-relaxed mb-6">
              Hospitals, e-commerce stores, colleges, and institutes spend heavily to maintain manual
              customer service desks. Callwise AI delivers autonomous, multilingual voice agents that
              resolve calls instantly at a fraction of the cost.
            </p>

            {/* Value Props Checklist */}
            <div className="space-y-3.5 mb-8">
              <div className="flex items-center gap-3 text-xs text-slate-700 font-semibold">
                <div className="w-6 h-6 rounded-full bg-[#cdfb56]/40 flex items-center justify-center shrink-0">
                  <Check className="w-3.5 h-3.5 text-slate-950 stroke-[2.5]" />
                </div>
                <span>100 Free Voice Minutes on Instant Signup</span>
              </div>
              <div className="flex items-center gap-3 text-xs text-slate-700 font-semibold">
                <div className="w-6 h-6 rounded-full bg-[#cdfb56]/40 flex items-center justify-center shrink-0">
                  <Check className="w-3.5 h-3.5 text-slate-950 stroke-[2.5]" />
                </div>
                <span>Natural Hinglish, Telugu, Tamil, Kannada + 10 Dialects</span>
              </div>
              <div className="flex items-center gap-3 text-xs text-slate-700 font-semibold">
                <div className="w-6 h-6 rounded-full bg-[#cdfb56]/40 flex items-center justify-center shrink-0">
                  <Check className="w-3.5 h-3.5 text-slate-950 stroke-[2.5]" />
                </div>
                <span>80%+ Cost Reduction vs. Traditional Call Centers</span>
              </div>
              <div className="flex items-center gap-3 text-xs text-slate-700 font-semibold">
                <div className="w-6 h-6 rounded-full bg-[#cdfb56]/40 flex items-center justify-center shrink-0">
                  <Check className="w-3.5 h-3.5 text-slate-950 stroke-[2.5]" />
                </div>
                <span>Patient Bookings, Order Queries, Admissions & Helplines</span>
              </div>
            </div>

          </div>
        </div>
      </main>

      {/* Footer */}
      <footer className="w-full max-w-7xl mx-auto px-4 sm:px-6 py-6 text-center text-xs text-slate-400">
        &copy; {new Date().getFullYear()} Callwise Inc. Enterprise Multilingual Voice Telephony.
      </footer>
    </div>
  );
}

