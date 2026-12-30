"use client";

import React, { useState } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/context/AuthContext";
import { authApi } from "@/lib/api/authApi";
import { DEMO_LOGIN, DEMO_FILL_ENABLED, makeDemoSignupData } from "@/lib/demoSignupData";
import GoogleSignInButton from "@/components/aeline/GoogleSignInButton";
import {
  X,
  Mail,
  Lock,
  ArrowRight,
  Sparkles,
  Bot,
  Building2,
  CheckCircle2,
  ShieldCheck,
  Zap,
  User,
  UserPlus,
  Eye,
  EyeOff,
  AlertCircle,
  Check,
  LogIn,
} from "lucide-react";

export type AuthMode = "login" | "signup" | "signin" | "get-started";

interface AuthOnboardingModalProps {
  isOpen: boolean;
  onClose: () => void;
  initialMode?: AuthMode;
}

export default function AuthOnboardingModal({
  isOpen,
  onClose,
  initialMode = "signup",
}: AuthOnboardingModalProps) {
  const router = useRouter();
  const { login, refreshUser } = useAuth();

  // Normalize initial mode: "signin" -> "login", "get-started" -> "signup"
  const normalizedInitialMode =
    initialMode === "login" || initialMode === "signin" ? "login" : "signup";

  const [mode, setMode] = useState<"login" | "signup">(normalizedInitialMode);
  const [step, setStep] = useState<1 | 2 | 3>(1); // 1: Auth form, 2: Workspace personalization, 3: Launching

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
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [forgotPasswordNotice, setForgotPasswordNotice] = useState<string | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const [prevOpen, setPrevOpen] = useState(isOpen);
  if (isOpen !== prevOpen) {
    setPrevOpen(isOpen);
    if (isOpen) {
      setMode(initialMode === "login" || initialMode === "signin" ? "login" : "signup");
      setStep(1);
      setErrorMessage(null);
      setForgotPasswordNotice(null);
    }
  }

  if (!isOpen) return null;

  // Password strength helper
  const getPasswordStrength = (pass: string) => {
    if (!pass) return { score: 0, label: "Empty", color: "bg-slate-200" };
    if (pass.length < 6) return { score: 1, label: "Weak", color: "bg-rose-500" };
    if (pass.length < 10) return { score: 2, label: "Moderate", color: "bg-amber-500" };
    return { score: 3, label: "Strong", color: "bg-emerald-500" };
  };

  const passwordStrength = getPasswordStrength(password);

  // Submit Handler for Step 1
  const handleAuthSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    setErrorMessage(null);
    setForgotPasswordNotice(null);

    if (!email.trim()) {
      setErrorMessage("Please enter a valid work email address.");
      return;
    }

    if (!password) {
      setErrorMessage("Please enter a secure password.");
      return;
    }

    // LOG IN FLOW (Existing user)
    if (mode === "login") {
      setIsSubmitting(true);
      login(email.trim(), password)
        .then(() => {
          setIsSubmitting(false);
          onClose();
          router.push("/dashboard");
        })
        .catch((err: unknown) => {
          setIsSubmitting(false);
          const errObj = err as { message?: string };
          setErrorMessage(errObj?.message || "Authentication failed. Please verify credentials.");
        });
      return;
    }

    // SIGN UP FLOW (New user registration)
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
        setErrorMessage("Please accept the Terms of Service & Privacy Policy to proceed.");
        return;
      }

      // Auto-derive workspace name if not entered
      if (!workspaceName.trim()) {
        const domain = email.includes("@") ? email.split("@")[1].split(".")[0] : "Business";
        setWorkspaceName(domain.charAt(0).toUpperCase() + domain.slice(1) + " AI Call Center");
      }

      // Proceed to Step 2 for workspace personalization
      setStep(2);
    }
  };

  // Submit Handler for Step 2: create the Supabase account with the workspace details
  const handleStep2Submit = (e: React.FormEvent) => {
    e.preventDefault();
    setIsSubmitting(true);
    setStep(3);

    authApi
      .signup({ email, password, fullName, workspaceName, agentUseCase, primaryLanguage })
      .then(async (result) => {
        if (result.session) {
          await refreshUser();
          setIsSubmitting(false);
          onClose();
          router.push("/dashboard");
          return;
        }
        // "Confirm email" is on: the account exists once the emailed link is opened.
        setIsSubmitting(false);
        setPassword("");
        setConfirmPassword("");
        setMode("login");
        setStep(1);
        setForgotPasswordNotice(result.message || "Check your inbox for a confirmation link, then log in.");
      })
      .catch((err: unknown) => {
        setIsSubmitting(false);
        setStep(1);
        const errObj = err as { message?: string };
        setErrorMessage(errObj?.message || "Registration failed. Please try again.");
      });
  };

  // Test helper for the sign-up form (see makeDemoSignupData): shows the generated password.
  const handleDemoSignupFill = () => {
    if (DEMO_LOGIN) {
      // Demo test account configured at build time: always log in with it.
      setMode("login");
      setStep(1);
      setEmail(DEMO_LOGIN.email);
      setPassword(DEMO_LOGIN.password);
      setShowPassword(false);
      setErrorMessage(null);
      setForgotPasswordNotice(null);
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
    setForgotPasswordNotice(null);
    if (!email.trim()) {
      setErrorMessage("Please type your email above first to receive reset instructions.");
      return;
    }
    authApi
      .recoverPassword(email)
      .then((message) => setForgotPasswordNotice(message))
      .catch((err: unknown) => {
        const errObj = err as { message?: string };
        setErrorMessage(errObj?.message || "Could not send the reset email. Please try again.");
      });
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-3 sm:p-4 md:p-6 bg-black/60 backdrop-blur-md animate-in fade-in duration-200">
      <div className="relative w-full max-w-lg bg-white rounded-3xl sm:rounded-[36px] overflow-hidden shadow-[0_24px_70px_rgba(15,23,42,0.2)] border border-slate-200/90 p-6 sm:p-9 text-slate-900 transition-all max-h-[92vh] overflow-y-auto">
        {/* Subtle Top Specular Sheen */}
        <div className="pointer-events-none absolute inset-x-8 top-0 h-[1.5px] bg-gradient-to-r from-transparent via-slate-300 to-transparent opacity-80" />

        {/* Close Button */}
        <button
          onClick={onClose}
          className="absolute top-5 right-5 sm:top-6 sm:right-6 w-8 h-8 rounded-full bg-slate-100 hover:bg-slate-200 text-slate-600 hover:text-slate-950 flex items-center justify-center transition-colors cursor-pointer"
          aria-label="Close modal"
        >
          <X className="w-4 h-4" />
        </button>

        {/* Mode Switcher Pills (Log In vs Sign Up for New Users) */}
        {step === 1 && (
          <div className="flex items-center justify-center mb-6">
            <div className="flex p-1 bg-slate-100 rounded-full border border-slate-200/80">
              <button
                type="button"
                onClick={() => {
                  setMode("login");
                  setErrorMessage(null);
                  setForgotPasswordNotice(null);
                }}
                className={`px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-wider transition-all duration-200 cursor-pointer flex items-center gap-1.5 ${
                  mode === "login"
                    ? "bg-slate-950 text-white shadow-xs"
                    : "text-slate-600 hover:text-slate-950"
                }`}
              >
                <LogIn className="w-3 h-3" />
                <span>Log In</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  setMode("signup");
                  setErrorMessage(null);
                  setForgotPasswordNotice(null);
                }}
                className={`px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-wider transition-all duration-200 cursor-pointer flex items-center gap-1.5 ${
                  mode === "signup"
                    ? "bg-slate-950 text-white shadow-xs"
                    : "text-slate-600 hover:text-slate-950"
                }`}
              >
                <UserPlus className="w-3 h-3 text-[#cdfb56]" />
                <span>Sign Up Free</span>
              </button>
            </div>
          </div>
        )}

        {/* STEP 1: Main Authentication Form */}
        {step === 1 && (
          <div>
            {/* Header Content */}
            <div className="mb-5 text-center">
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
              <h3 className="text-2xl sm:text-3xl font-black text-slate-950 tracking-tight">
                {mode === "login" ? "Log in to Callwise AI" : "Create Your Free Account"}
              </h3>
              <p className="text-xs sm:text-sm text-slate-500 mt-1 max-w-sm mx-auto">
                {mode === "login"
                  ? "Access your live AI voice call center, active telephony lines, and telemetry."
                  : "Deploy an AI agent call center in minutes for hospitals, e-commerce, institutes & enterprises."}
              </p>
            </div>

            {/* Error Message Alert */}
            {errorMessage && (
              <div className="mb-4 p-3 rounded-2xl bg-rose-50 border border-rose-200 flex items-start gap-2.5 text-xs text-rose-800 animate-in fade-in">
                <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
                <span>{errorMessage}</span>
              </div>
            )}

            {/* Notice Alert (e.g. Forgot Password) */}
            {forgotPasswordNotice && (
              <div className="mb-4 p-3 rounded-2xl bg-blue-50 border border-blue-200 flex items-start gap-2.5 text-xs text-blue-800 animate-in fade-in">
                <Check className="w-4 h-4 text-blue-600 shrink-0 mt-0.5" />
                <span>{forgotPasswordNotice}</span>
              </div>
            )}

            <GoogleSignInButton mode={mode} workspaceName={workspaceName} />

            <form onSubmit={handleAuthSubmit} className="space-y-3.5">
              {/* Full Name field (Only in Sign Up for New Users) */}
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

              {/* Email Address */}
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

              {/* Company / Workplace Name (Sign Up only) */}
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

                {/* Password Strength Meter in Sign Up */}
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

              {/* Confirm Password (Sign Up only) */}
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

              {/* Options Row */}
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

              {/* Action Submit */}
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
                        : "CREATE ACCOUNT & SETUP WORKSPACE"}
                    </span>
                    <ArrowRight className="w-3.5 h-3.5 text-[#cdfb56]" />
                  </>
                )}
              </button>

              {/* Mode Toggle Switch Prompt at Bottom */}
              <div className="pt-2 text-center text-xs text-slate-500">
                {mode === "login" ? (
                  <p>
                    Don&apos;t have an account?{" "}
                    <button
                      type="button"
                      onClick={() => {
                        setMode("signup");
                        setErrorMessage(null);
                        setForgotPasswordNotice(null);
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
                        setForgotPasswordNotice(null);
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
        )}

        {/* STEP 2: Onboarding Setup (Workspace & Use Case for New Users) */}
        {step === 2 && (
          <div>
            <div className="mb-5 text-center">
              <div className="inline-flex items-center gap-1.5 text-[10px] font-bold text-[#0a3d1b] bg-[#cdfb56] px-2.5 py-0.5 rounded-full uppercase tracking-wider mb-2 shadow-2xs">
                <CheckCircle2 className="w-3 h-3 text-[#0a3d1b]" />
                <span>Step 2 of 2: Setup Workspace</span>
              </div>
              <h3 className="text-2xl sm:text-3xl font-black text-slate-950 tracking-tight">
                Personalize Your Voice AI
              </h3>
              <p className="text-xs sm:text-sm text-slate-500 mt-1 max-w-sm mx-auto">
                Configure your organization details to preload your voice models.
              </p>
            </div>

            <form onSubmit={handleStep2Submit} className="space-y-3.5">
              <div>
                <label className="block text-xs font-bold text-slate-700 uppercase tracking-wider mb-1">
                  Your Full Name
                </label>
                <input
                  type="text"
                  required
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="e.g. Dr. Rajesh Sharma"
                  className="w-full px-4 py-2.5 text-xs sm:text-sm bg-slate-50 border border-slate-200 rounded-2xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-slate-900 text-slate-900"
                />
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 uppercase tracking-wider mb-1">
                  Company or Workplace Name
                </label>
                <div className="relative">
                  <Building2 className="w-4 h-4 text-slate-400 absolute left-3.5 top-1/2 -translate-y-1/2" />
                  <input
                    type="text"
                    required
                    value={workspaceName}
                    onChange={(e) => setWorkspaceName(e.target.value)}
                    placeholder="e.g. Metro Care Hospital, QuickCart Retail, Apex Institute"
                    className="w-full pl-10 pr-4 py-2.5 text-xs sm:text-sm bg-slate-50 border border-slate-200 rounded-2xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-slate-900 text-slate-900"
                  />
                </div>
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 uppercase tracking-wider mb-1">
                  Primary Voice Call Center Purpose
                </label>
                <select
                  value={agentUseCase}
                  onChange={(e) => setAgentUseCase(e.target.value)}
                  className="w-full px-3.5 py-2.5 text-xs sm:text-sm bg-slate-50 border border-slate-200 rounded-2xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-slate-900 text-slate-900 cursor-pointer"
                >
                  <option value="Customer Support & Inquiries (E-commerce / Retail)">
                    Customer Support & Inquiries (E-commerce / Retail)
                  </option>
                  <option value="Patient Appointments & Reception (Hospitals & Clinics)">
                    Patient Appointments & Reception (Hospitals & Clinics)
                  </option>
                  <option value="Admissions & Student Counseling (Colleges & Institutes)">
                    Admissions & Student Counseling (Colleges & Institutes)
                  </option>
                  <option value="Order Tracking, Delivery & Return Inquiries">
                    Order Tracking, Delivery & Return Inquiries
                  </option>
                  <option value="Payment Follow-ups, Reminders & Collections">
                    Payment Follow-ups, Reminders & Collections
                  </option>
                  <option value="24/7 Multilingual Inbound Helpline">
                    24/7 Multilingual Inbound Helpline
                  </option>
                </select>
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 uppercase tracking-wider mb-1">
                  Primary Multilingual Dialect
                </label>
                <select
                  value={primaryLanguage}
                  onChange={(e) => setPrimaryLanguage(e.target.value)}
                  className="w-full px-3.5 py-2.5 text-xs sm:text-sm bg-slate-50 border border-slate-200 rounded-2xl focus:bg-white focus:outline-none focus:ring-2 focus:ring-slate-900 text-slate-900 cursor-pointer"
                >
                  <option value="Hindi + English (Hinglish)">Hindi + English (Hinglish)</option>
                  <option value="Telugu + English">Telugu + English</option>
                  <option value="Tamil + English">Tamil + English</option>
                  <option value="Kannada + English">Kannada + English</option>
                  <option value="Marathi + English">Marathi + English</option>
                  <option value="Bengali + English">Bengali + English</option>
                </select>
              </div>

              <button
                type="submit"
                className="w-full mt-3 bg-[#cdfb56] hover:bg-[#bef03f] text-slate-950 font-black py-3 sm:py-3.5 rounded-full text-xs uppercase tracking-wider transition-all duration-200 flex items-center justify-center gap-2 shadow-[0_4px_16px_rgba(205,251,86,0.35)] hover:scale-[1.01] active:scale-98 cursor-pointer"
              >
                <span>CREATE ACCOUNT & LAUNCH DASHBOARD</span>
                <ArrowRight className="w-4 h-4 text-slate-950" />
              </button>

            </form>
          </div>
        )}

        {/* STEP 3: Animated Transitioning to Dashboard */}
        {step === 3 && (
          <div className="py-12 text-center flex flex-col items-center justify-center">
            <div className="w-16 h-16 rounded-full bg-[#cdfb56]/30 border border-[#cdfb56] flex items-center justify-center mb-5 animate-pulse">
              <Bot className="w-8 h-8 text-slate-950" />
            </div>
            <h3 className="text-2xl font-black text-slate-950 tracking-tight mb-2">
              Creating your account...
            </h3>
            <p className="text-xs text-slate-500 max-w-xs leading-relaxed mb-6">
              Setting up your account and workspace. This takes a few seconds.
            </p>
            <div className="w-48 h-1.5 bg-slate-100 rounded-full overflow-hidden">
              <div className="w-full h-full bg-slate-950 rounded-full animate-[progress_1s_ease-in-out_infinite]" />
            </div>
          </div>
        )}

        {/* Security & Grounding Micro-Footer */}
        {step !== 3 && (
          <div className="mt-5 pt-4 border-t border-slate-100 flex items-center justify-center gap-4 text-[10.5px] text-slate-500">
            <span className="flex items-center gap-1">
              <ShieldCheck className="w-3.5 h-3.5 text-emerald-600" />
              FERPA & DPDP Grounded
            </span>
            <span>•</span>
            <span className="flex items-center gap-1">
              <Zap className="w-3.5 h-3.5 text-amber-500" />
              Sub-140ms SIP Engine
            </span>
          </div>
        )}
      </div>
    </div>
  );
}
