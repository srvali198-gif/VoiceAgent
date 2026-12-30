import { test, describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

describe("Swaram V1 Security & Integration Verification Suite", () => {
  describe("P0: Authentication Architecture & Token Isolation", () => {
    test("tokenStorage returns null and never stores access tokens in localStorage", async () => {
      const store = {};
      globalThis.localStorage = {
        getItem: (k) => store[k] ?? null,
        setItem: (k, v) => { store[k] = String(v); },
        removeItem: (k) => { delete store[k]; },
        clear: () => { Object.keys(store).forEach((k) => delete store[k]); },
      };

      const { tokenStorage } = await import("../src/lib/auth/tokenStorage.ts");
      
      // Verification: tokenStorage never holds or exposes tokens to JS
      assert.equal(tokenStorage.getToken(), null);
      tokenStorage.setToken("sample_jwt");
      assert.equal(tokenStorage.getToken(), null);
      assert.equal(Object.keys(store).length, 0, "localStorage should not contain tokens");
    });

    test("Source code and client builds do not contain SUPABASE_JWT_SECRET", () => {
      function searchDir(dir, query) {
        if (!fs.existsSync(dir)) return [];
        const matches = [];
        const entries = fs.readdirSync(dir, { withFileTypes: true });
        for (const entry of entries) {
          const fullPath = path.join(dir, entry.name);
          if (entry.isDirectory()) {
            matches.push(...searchDir(fullPath, query));
          } else if (entry.isFile() && (entry.name.endsWith(".js") || entry.name.endsWith(".ts") || entry.name.endsWith(".tsx"))) {
            const content = fs.readFileSync(fullPath, "utf8");
            if (content.includes(query)) {
              matches.push(fullPath);
            }
          }
        }
        return matches;
      }

      const srcMatches = searchDir(path.resolve("src"), "SUPABASE_JWT_SECRET");
      assert.deepEqual(srcMatches, [], "Found forbidden SUPABASE_JWT_SECRET in src files");

      const bundleMatches = searchDir(path.resolve(".next/static"), "SUPABASE_JWT_SECRET");
      assert.deepEqual(bundleMatches, [], "Found forbidden SUPABASE_JWT_SECRET in client bundles");
    });

    test("Login route sets HttpOnly session cookies and returns ZERO tokens in JSON body", () => {
      const loginRouteSrc = fs.readFileSync(path.resolve("src/app/api/auth/login/route.ts"), "utf8");
      // The cookie strings live in the shared helper used by login, sign-up and Google sign-in.
      const helperSrc = fs.readFileSync(path.resolve("src/lib/server/authSession.ts"), "utf8");
      assert.ok(loginRouteSrc.includes("sessionCookies("), "Login must set cookies through sessionCookies()");
      assert.ok(helperSrc.includes("swaram_session"), "Login must set swaram_session cookie");
      assert.ok(helperSrc.includes("swaram_refresh"), "Login must set swaram_refresh cookie");
      assert.ok(helperSrc.includes("HttpOnly"), "Cookies must be HttpOnly");
      assert.ok(helperSrc.includes("SameSite=Lax"), "Cookies must be SameSite=Lax");
      assert.ok(!loginRouteSrc.includes("token: accessToken"), "Login response JSON must NOT contain token: accessToken");
      assert.ok(loginRouteSrc.includes("validateCsrf"), "Login route must perform CSRF validation");
    });

    test("Session route verifies authentication via cookies and returns ZERO tokens in JSON", () => {
      const sessionRouteSrc = fs.readFileSync(path.resolve("src/app/api/auth/session/route.ts"), "utf8");
      assert.ok(!sessionRouteSrc.includes("token: token"), "Session route must NOT return token in JSON");
      assert.ok(sessionRouteSrc.includes("authenticated: !!sessionToken"), "Session route checks authenticated state via cookie");
    });

    test("Logout route revokes session and clears cookies with Max-Age=0", () => {
      const logoutRouteSrc = fs.readFileSync(path.resolve("src/app/api/auth/logout/route.ts"), "utf8");
      assert.ok(logoutRouteSrc.includes("Max-Age=0"), "Logout must clear cookies with Max-Age=0");
      assert.ok(logoutRouteSrc.includes("validateCsrf"), "Logout route must perform CSRF validation");
    });
  });

  describe("P0: Deployment Networking & BFF Architecture", () => {
    test("Backend BFF Proxy routes traffic and enforces CSRF protection", () => {
      const proxyRouteSrc = fs.readFileSync(path.resolve("src/app/api/backend/[...path]/route.ts"), "utf8");
      assert.ok(proxyRouteSrc.includes("BACKEND_INTERNAL_URL"), "Proxy must use private BACKEND_INTERNAL_URL");
      assert.ok(proxyRouteSrc.includes("validateCsrf"), "Proxy must enforce CSRF checks on mutations");
      assert.ok(proxyRouteSrc.includes("swaram_session"), "Proxy must forward swaram_session cookie as Bearer token");
      assert.ok(proxyRouteSrc.includes("refreshAccessToken"), "Proxy must handle automatic refresh on expiration");
    });

    test("ENV.API_BASE_URL is configured to same-origin /api/backend with no Docker hostnames", () => {
      const envSrc = fs.readFileSync(path.resolve("src/lib/config/env.ts"), "utf8");
      assert.ok(envSrc.includes("/api/backend"), "ENV.API_BASE_URL must default to same-origin /api/backend");
      assert.ok(!envSrc.includes("edu-voice-backend-staging"), "ENV must not expose internal docker hostnames to client");
    });
  });

  describe("Task 2: Agent Config Update Verb", () => {
    test("agentsApi uses PATCH for agent config update", () => {
      const agentsApiSrc = fs.readFileSync(path.resolve("src/lib/api/agentsApi.ts"), "utf8");
      assert.ok(
        agentsApiSrc.includes("apiClient.patch"),
        "agentsApi must use apiClient.patch for agent config"
      );
      assert.ok(
        !agentsApiSrc.includes("apiClient.put"),
        "agentsApi must NOT use apiClient.put for agent config"
      );
      assert.ok(
        agentsApiSrc.includes("/config"),
        "agentsApi must target /config endpoint"
      );
    });

    test("src/lib/api/agents.ts re-exports agentsApi", () => {
      const agentsSrc = fs.readFileSync(path.resolve("src/lib/api/agents.ts"), "utf8");
      assert.ok(
        agentsSrc.includes("export * from \"./agentsApi\";") || agentsSrc.includes("export { agentsApi }"),
        "src/lib/api/agents.ts must re-export agentsApi"
      );
    });
  });

  describe("Task 5: Voice Library Authenticity", () => {
    test("voiceLibrary contains authentic Sarvam Bulbul voices and no google audio URLs", () => {
      const voiceLibSrc = fs.readFileSync(path.resolve("src/data/mock/voiceLibrary.ts"), "utf8");
      const forbiddenUrl = "https://actions.google.com/sounds/v1/";
      assert.ok(
        !voiceLibSrc.includes(forbiddenUrl),
        "voiceLibrary must not use fake Google sound URLs"
      );
      assert.ok(
        voiceLibSrc.includes("provider: \"sarvam\""),
        "voiceLibrary voices must specify provider as sarvam"
      );
      const expectedVoices = ["ishita", "neha", "ritu", "priya", "shubh", "karun", "anushka", "arya"];
      for (const v of expectedVoices) {
        assert.ok(
          voiceLibSrc.includes(v),
          `voiceLibrary should contain canonical voice ID: ${v}`
        );
      }
    });
  });

  describe("Task 6: Route Architecture Reconciliation", () => {
    test("next.config.ts configures rewrites for root dashboard routes", () => {
      const nextConfigSrc = fs.readFileSync(path.resolve("next.config.ts"), "utf8");
      assert.ok(nextConfigSrc.includes("rewrites()"), "next.config.ts must define rewrites()");
      assert.ok(nextConfigSrc.includes("/dashboard/call-history"), "Rewrite must map calls to /dashboard/call-history");
      assert.ok(nextConfigSrc.includes("/dashboard/agents"), "Rewrite must map agents to /dashboard/agents");
      assert.ok(nextConfigSrc.includes("/dashboard/knowledge"), "Rewrite must map knowledge to /dashboard/knowledge");
    });
  });
});
