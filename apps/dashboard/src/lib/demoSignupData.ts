/**
 * Sample values for the "Fill with demo workplace registration data" link on the sign-up form.
 * For testing sign-up only: every click gives a new address (so it never collides with an
 * existing account) and a freshly generated password. Nothing here is a real credential.
 *
 * The address uses example.com, which never receives mail: to test the confirmation link,
 * replace it with a real inbox (e.g. yourname+test1@gmail.com).
 */
/**
 * Optional demo LOGIN for a throwaway test account, set at build time on the server.
 * WARNING: NEXT_PUBLIC_ values are compiled into the JavaScript every visitor downloads,
 * so this password is public. Use it only for an account with nothing real in it.
 * When both are set the demo link switches the form to Log In and fills them; when unset
 * the link fills sign-up test data instead (sign-up mode only).
 */
/** The demo fill link is shown in every build (Yasin's choice, 2026-12-06: keeps the Priya demo login). */
export const DEMO_FILL_ENABLED: boolean = true;

const demoLoginEmail = (process.env.NEXT_PUBLIC_DEMO_LOGIN_EMAIL || "").trim();
const demoLoginPassword = process.env.NEXT_PUBLIC_DEMO_LOGIN_PASSWORD || "";
export const DEMO_LOGIN: { email: string; password: string } | null =
  demoLoginEmail && demoLoginPassword ? { email: demoLoginEmail, password: demoLoginPassword } : null;

export interface DemoSignupData {
  fullName: string;
  email: string;
  workspaceName: string;
  agentUseCase: string;
  primaryLanguage: string;
  password: string;
}

function generatePassword(length = 16): string {
  const sets = ["ABCDEFGHJKLMNPQRSTUVWXYZ", "abcdefghijkmnopqrstuvwxyz", "23456789", "!@#$%^&*-_=+?"];
  const all = sets.join("");
  const random = new Uint32Array(length);
  crypto.getRandomValues(random);
  // One character from each set, the rest from all of them, then shuffle.
  const chars = sets.map((set, i) => set[random[i] % set.length]);
  for (let i = sets.length; i < length; i++) chars.push(all[random[i] % all.length]);
  const order = new Uint32Array(chars.length);
  crypto.getRandomValues(order);
  for (let i = chars.length - 1; i > 0; i--) {
    const j = order[i] % (i + 1);
    [chars[i], chars[j]] = [chars[j], chars[i]];
  }
  return chars.join("");
}

export function makeDemoSignupData(): DemoSignupData {
  const stamp = new Date().toISOString().replace(/\D/g, "").slice(0, 14); // yyyymmddhhmmss
  return {
    fullName: "Priya Sharma",
    email: `demo+${stamp}@example.com`,
    workspaceName: "QuickCart 24/7 AI Customer Desk",
    agentUseCase: "Customer Support & Inquiries (E-commerce / Retail)",
    primaryLanguage: "Hindi + English (Hinglish)",
    password: generatePassword(),
  };
}
