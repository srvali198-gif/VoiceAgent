import { test, describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

describe("Swaram V1 Human Handoff Frontend & BFF Normalization Suite", () => {
  describe("Task 1: handoffApi.ts Canonical Endpoint Paths", () => {
    test("handoffApi source code contains ZERO /api/v1/ redundant prefixes", () => {
      const handoffSrc = fs.readFileSync(
        path.resolve("src/lib/api/handoffApi.ts"),
        "utf8"
      );

      assert.ok(
        !handoffSrc.includes("/api/v1/"),
        "handoffApi.ts must not contain redundant /api/v1/ prefixes"
      );

      // Verify all 7 operations use relative /organizations/... paths
      assert.ok(
        handoffSrc.includes("`/organizations/${organizationId}/handoff/config`"),
        "getConfig must target /organizations/${organizationId}/handoff/config"
      );
      assert.ok(
        handoffSrc.includes("`/organizations/${organizationId}/handoff/direct`"),
        "saveDirectCounselor must target /organizations/${organizationId}/handoff/direct"
      );
      assert.ok(
        handoffSrc.includes("`/organizations/${organizationId}/handoff/group`"),
        "saveCounselorGroup must target /organizations/${organizationId}/handoff/group"
      );
      assert.ok(
        handoffSrc.includes("`/organizations/${organizationId}/handoff/validate`"),
        "validateConfig must target /organizations/${organizationId}/handoff/validate"
      );
      assert.ok(
        handoffSrc.includes("`/organizations/${organizationId}/handoff/activate`"),
        "activateConfig must target /organizations/${organizationId}/handoff/activate"
      );
      assert.ok(
        handoffSrc.includes("`/organizations/${organizationId}/handoff/disable`"),
        "disableConfig must target /organizations/${organizationId}/handoff/disable"
      );
      assert.ok(
        handoffSrc.includes("`/organizations/${organizationId}/handoff/history"),
        "getHistory must target /organizations/${organizationId}/handoff/history"
      );
    });

    test("All seven handoffApi methods construct expected /api/backend/ browser URLs", () => {
      const handoffSrc = fs.readFileSync(
        path.resolve("src/lib/api/handoffApi.ts"),
        "utf8"
      );

      // Verify exact relative endpoint strings in handoffApi.ts
      const expectedEndpoints = [
        "/organizations/${organizationId}/handoff/config",
        "/organizations/${organizationId}/handoff/direct",
        "/organizations/${organizationId}/handoff/group",
        "/organizations/${organizationId}/handoff/validate",
        "/organizations/${organizationId}/handoff/activate",
        "/organizations/${organizationId}/handoff/disable",
        "/organizations/${organizationId}/handoff/history?limit=${limit}&offset=${offset}",
      ];

      for (const ep of expectedEndpoints) {
        assert.ok(
          handoffSrc.includes(ep),
          `handoffApi.ts must define endpoint: ${ep}`
        );
      }

      // Simulate apiClient URL construction (client.ts line 30-32: ${ENV.API_BASE_URL}${endpoint})
      const API_BASE_URL = "/api/backend";
      const orgId = "8e316e4c-1c91-41d9-b784-219985273878";

      function constructBrowserUrl(endpoint) {
        return `${API_BASE_URL}${endpoint.startsWith("/") ? "" : "/"}${endpoint}`;
      }

      const browserUrls = expectedEndpoints.map((ep) =>
        constructBrowserUrl(
          ep
            .replace("${organizationId}", orgId)
            .replace("${limit}", "50")
            .replace("${offset}", "0")
        )
      );

      const expectedBrowserUrls = [
        `/api/backend/organizations/${orgId}/handoff/config`,
        `/api/backend/organizations/${orgId}/handoff/direct`,
        `/api/backend/organizations/${orgId}/handoff/group`,
        `/api/backend/organizations/${orgId}/handoff/validate`,
        `/api/backend/organizations/${orgId}/handoff/activate`,
        `/api/backend/organizations/${orgId}/handoff/disable`,
        `/api/backend/organizations/${orgId}/handoff/history?limit=50&offset=0`,
      ];

      for (let i = 0; i < expectedBrowserUrls.length; i++) {
        assert.equal(
          browserUrls[i],
          expectedBrowserUrls[i],
          `Browser URL mismatch for operation ${i + 1}`
        );
        // Strictly verify that /api/v1 is never in browser URL
        assert.ok(
          !browserUrls[i].includes("/api/v1"),
          `Browser URL must not contain /api/v1: ${browserUrls[i]}`
        );
      }
    });
  });

  describe("Task 2: Defensive BFF Normalization (route.ts)", () => {
    test("BFF proxy source code implements defensive leading prefix normalization", () => {
      const proxySrc = fs.readFileSync(
        path.resolve("src/app/api/backend/[...path]/route.ts"),
        "utf8"
      );

      // Verify defensive normalization pattern
      assert.ok(
        proxySrc.includes("normalizedPath"),
        "BFF proxy must compute normalizedPath"
      );
      assert.ok(
        proxySrc.includes("api/v1") && proxySrc.includes("replace"),
        "BFF proxy must strip redundant leading api/v1 or v1 prefixes"
      );
      assert.ok(
        proxySrc.includes("searchParams"),
        "BFF proxy must preserve search query parameters"
      );
      assert.ok(
        proxySrc.includes("validateCsrf"),
        "BFF proxy must preserve CSRF validation"
      );
    });

    test("Defensive URL resolution resolves correctly for both clean and legacy-prefixed paths", () => {
      const BACKEND_INTERNAL_URL = "http://edu-voice-ai-backend:8000/api/v1";

      function resolveTargetUrl(pathInput, searchParams = "") {
        const pathSegment = Array.isArray(pathInput) ? pathInput.join("/") : pathInput;
        let normalizedPath = pathSegment;
        const backendBase = BACKEND_INTERNAL_URL.replace(/\/+$/, "");
        if (backendBase.endsWith("/api/v1")) {
          normalizedPath = normalizedPath.replace(/^(?:api\/v1|v1)\/?/, "");
        } else if (backendBase.endsWith("/v1")) {
          normalizedPath = normalizedPath.replace(/^v1\/?/, "");
        }
        return normalizedPath
          ? `${backendBase}/${normalizedPath}${searchParams}`
          : `${backendBase}${searchParams}`;
      }

      const orgId = "8e316e4c-1c91-41d9-b784-219985273878";
      const expectedUpstream = `http://edu-voice-ai-backend:8000/api/v1/organizations/${orgId}/handoff/validate`;

      // 1. Standard canonical path (from updated handoffApi)
      const cleanUrl = resolveTargetUrl(["organizations", orgId, "handoff", "validate"]);
      assert.equal(cleanUrl, expectedUpstream);

      // 2. Legacy / cached path with leading api/v1/
      const legacyUrl = resolveTargetUrl(["api", "v1", "organizations", orgId, "handoff", "validate"]);
      assert.equal(legacyUrl, expectedUpstream, "Legacy api/v1 path must be normalized to single /api/v1");

      // 3. Alternate v1/ leading prefix
      const v1Url = resolveTargetUrl(["v1", "organizations", orgId, "handoff", "validate"]);
      assert.equal(v1Url, expectedUpstream, "Leading v1/ path must be normalized to single /api/v1");

      // 4. Query parameters preserved exactly
      const historyUrl = resolveTargetUrl(
        ["organizations", orgId, "handoff", "history"],
        "?limit=50&offset=0"
      );
      assert.equal(
        historyUrl,
        `http://edu-voice-ai-backend:8000/api/v1/organizations/${orgId}/handoff/history?limit=50&offset=0`
      );

      // 5. Query parameters preserved when legacy prefix normalized
      const legacyHistoryUrl = resolveTargetUrl(
        ["api", "v1", "organizations", orgId, "handoff", "history"],
        "?limit=50&offset=0"
      );
      assert.equal(
        legacyHistoryUrl,
        `http://edu-voice-ai-backend:8000/api/v1/organizations/${orgId}/handoff/history?limit=50&offset=0`
      );

      // 6. Absolute negative assertion: NEVER produce double prefix
      assert.ok(!cleanUrl.includes("/api/v1/api/v1/"));
      assert.ok(!legacyUrl.includes("/api/v1/api/v1/"));
      assert.ok(!v1Url.includes("/api/v1/api/v1/"));
    });
  });

  describe("Task 3: Non-Regression across Other API Modules", () => {
    test("Other API modules do not have /api/v1/ prefixes in their endpoint definitions", () => {
      const apiDir = path.resolve("src/lib/api");
      const files = ["agentsApi.ts", "callsApi.ts", "leadsApi.ts", "telephonyApi.ts", "organizationsApi.ts", "knowledgeApi.ts", "usageApi.ts", "authApi.ts"];

      for (const file of files) {
        const filePath = path.join(apiDir, file);
        if (fs.existsSync(filePath)) {
          const content = fs.readFileSync(filePath, "utf8");
          // Check that apiClient calls don't include /api/v1
          assert.ok(
            !content.includes("`/api/v1/"),
            `${file} must not contain \`/api/v1/ endpoint paths`
          );
          assert.ok(
            !content.includes("'/api/v1/"),
            `${file} must not contain '/api/v1/ endpoint paths`
          );
        }
      }
    });
  });
});
