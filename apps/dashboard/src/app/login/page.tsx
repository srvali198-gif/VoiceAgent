import { Metadata } from "next";
import AuthPageClient from "@/components/aeline/AuthPageClient";

export const metadata: Metadata = {
  title: "Log In — Callwise AI Voice Operations",
  description: "Log in to your Callwise AI voice operations workspace and telephony console.",
};

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ [key: string]: string | string[] | undefined }>;
}) {
  // Set by /api/auth/callback when "Continue with Google" fails.
  const { auth_error } = await searchParams;
  const initialError = typeof auth_error === "string" ? auth_error : undefined;
  return <AuthPageClient initialMode="login" initialError={initialError} />;
}
