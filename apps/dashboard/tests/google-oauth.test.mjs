import { test, describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createHash } from "node:crypto";

const oauth = await import("../src/lib/server/googleOAuth.ts");

describe("Continue with Google (Supabase PKCE)", () => {
  test("code verifier is RFC 7636 shaped and the challenge is its S256 hash", async () => {
    const verifier = oauth.makeCodeVerifier();
    assert.match(verifier, /^[A-Za-z0-9\-_]{43,128}$/);
    assert.notEqual(verifier, oauth.makeCodeVerifier(), "every start gets a new verifier");
    const expected = createHash("sha256").update(verifier).digest("base64url");
    assert.equal(await oauth.codeChallengeFor(verifier), expected);
  });

  test("authorize URL asks Supabase for Google with an S256 challenge and our callback", () => {
    const url = new URL(oauth.buildAuthorizeUrl("https://x.supabase.co/", "https://callwise.in/api/auth/callback", "abc"));
    assert.equal(url.origin + url.pathname, "https://x.supabase.co/auth/v1/authorize");
    assert.equal(url.searchParams.get("provider"), "google");
    assert.equal(url.searchParams.get("redirect_to"), "https://callwise.in/api/auth/callback");
    assert.equal(url.searchParams.get("code_challenge"), "abc");
    assert.equal(url.searchParams.get("code_challenge_method"), "s256");
  });

  test("production keeps the round trip on SITE_URL; localhost dev keeps its own origin", () => {
    const site = "https://callwise.in";
    assert.deepEqual(oauth.resolveOAuthOrigin("https://callwise.in", site, true), { origin: site, mustRedirect: false });
    assert.deepEqual(oauth.resolveOAuthOrigin("https://www.callwise.in", site, true), { origin: site, mustRedirect: true });
    assert.deepEqual(oauth.resolveOAuthOrigin("http://192.0.2.10", site, true), { origin: site, mustRedirect: true });
    assert.deepEqual(oauth.resolveOAuthOrigin("http://localhost:3000", site, true), { origin: site, mustRedirect: true });
    assert.deepEqual(oauth.resolveOAuthOrigin("http://localhost:3000", site, false), {
      origin: "http://localhost:3000",
      mustRedirect: false,
    });
    assert.deepEqual(oauth.resolveOAuthOrigin("not a url", site, false), { origin: site, mustRedirect: true });
  });

  test("OAuth cookies are HttpOnly, Lax, scoped to the callback and short-lived", () => {
    const c = oauth.oauthCookie(oauth.OAUTH_VERIFIER_COOKIE, "v", true);
    for (const part of ["HttpOnly", "SameSite=Lax", "Secure", "Path=/api/auth/callback", "Max-Age=600"]) {
      assert.ok(c.includes(part), `${part} missing in ${c}`);
    }
    assert.ok(!oauth.oauthCookie("x", "", false, 0).includes("Secure"));
    assert.ok(oauth.oauthCookie("x", "", false, 0).includes("Max-Age=0"));
  });

  test("workspace name and error text are cleaned and capped", () => {
    assert.equal(oauth.cleanWorkspaceName("  Apex\n\tInstitute  "), "Apex Institute");
    assert.equal(oauth.cleanWorkspaceName(42), "");
    assert.equal(oauth.cleanWorkspaceName("x".repeat(400)).length, 255);
    assert.equal(oauth.oauthErrorMessage("access_denied", null), "Google sign-in was cancelled.");
    assert.ok(oauth.oauthErrorMessage("server_error", "y".repeat(500)).length < 200);
    assert.match(oauth.oauthErrorMessage(null, null), /did not complete/);
  });

  test("callback needs the verifier cookie, sets the normal session cookies and creates the workspace", () => {
    const src = fs.readFileSync(path.resolve("src/app/api/auth/callback/route.ts"), "utf8");
    assert.ok(src.includes("grant_type=pkce"));
    assert.ok(src.includes("OAUTH_VERIFIER_COOKIE"));
    assert.ok(src.includes("sessionCookies("));
    assert.ok(src.includes("ensureWorkspace("));
    assert.ok(!/access_token\s*:/.test(src.replace(/data\?\.access_token|data\.access_token/g, "")), "no tokens in a response body");
  });

  test("no Google client secret or Supabase secret key in the dashboard source", () => {
    const files = ["src/app/api/auth/google/route.ts", "src/app/api/auth/callback/route.ts", "src/lib/server/googleOAuth.ts"];
    for (const f of files) {
      const src = fs.readFileSync(path.resolve(f), "utf8");
      assert.ok(!/GOCSPX-|client_secret|sb_secret_|service_role/i.test(src), `secret-looking text in ${f}`);
    }
  });

  test("auth forms show Continue with Google next to the demo fill link", () => {
    for (const f of ["src/components/aeline/AuthOnboardingModal.tsx", "src/components/aeline/AuthPageClient.tsx"]) {
      const ui = fs.readFileSync(path.resolve(f), "utf8");
      assert.ok(ui.includes("DEMO_FILL_ENABLED && "), `${f} must gate the demo link`);
      assert.ok(ui.includes("<GoogleSignInButton"), `${f} must show Continue with Google`);
    }
  });
});
