import { Metadata } from "next";
import AuthPageClient from "@/components/aeline/AuthPageClient";

export const metadata: Metadata = {
  title: "Sign Up Free — Callwise AI Voice Operations",
  description: "Create your free Callwise AI account and deploy autonomous collegiate voice telephony.",
};

export default function SignUpPage() {
  return <AuthPageClient initialMode="signup" />;
}

