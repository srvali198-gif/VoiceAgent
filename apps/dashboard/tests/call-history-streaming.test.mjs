import { test, describe } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

describe("Swaram V1 Call History, Transcripts & Recording Streaming Suite", () => {
  describe("Fix 1: Call History Loading, Error & Empty States", () => {
    // The page now renders the Callwise CallHistoryScreen; the list comes from useCalls (TanStack Query),
    // which ends loading on success and on error, so the guarantees are checked on that screen.
    const page = fs.readFileSync(path.resolve("src/app/dashboard/call-history/page.tsx"), "utf8");
    test("Call history uses authenticated call details and audio", () => {
      for (const expected of ["callsApi.getCallDetails(", "callsApi.getRecordingStreamUrl(", "<audio", "controls", "transcriptCall.id"]) {
        assert.ok(page.includes(expected), expected);
      }
    });
    test("The initial call history request ends loading on success or failure", () => {
      const effect = page.slice(page.indexOf("let isMounted = true;"), page.indexOf("isMounted = false;"));
      assert.match(effect, /\.finally\(\(\) => \{\s*if \(isMounted\) setIsLoadingCalls\(false\)/);
    });
    test("Call list handles loading, retry and empty states", () => {
      for (const expected of ["isLoadingCalls ?", "apiError ?", "onClick={fetchCalls}", "filteredCalls.length === 0", "callsApi.listCalls("]) {
        assert.ok(page.includes(expected), expected);
      }
    });
  });

  describe("Fix 2: BFF Proxy Audio Streaming & Range Header Forwarding in route.ts", () => {
    test("BFF proxy forwards Range and Accept headers to internal backend", () => {
      const routeSrc = fs.readFileSync(
        path.resolve("src/app/api/backend/[...path]/route.ts"),
        "utf8"
      );

      // Range request header forwarding
      assert.ok(
        routeSrc.includes('const clientRange = req.headers.get("range");'),
        "Must extract Range header from incoming request"
      );
      assert.ok(
        routeSrc.includes('forwardHeaders["Range"] = clientRange;'),
        "Must forward Range header to upstream backend"
      );

      // Dynamic Accept header forwarding
      assert.ok(
        routeSrc.includes('const clientAccept = req.headers.get("accept");'),
        "Must extract Accept header from incoming request"
      );
      assert.ok(
        routeSrc.includes('forwardHeaders["Accept"] = clientAccept;'),
        "Must preserve incoming Accept header instead of hardcoding JSON"
      );
    });

    test("BFF proxy preserves HTTP 206 responses, streams body without memory buffering, and forwards audio headers", () => {
      const routeSrc = fs.readFileSync(
        path.resolve("src/app/api/backend/[...path]/route.ts"),
        "utf8"
      );

      // Verify streaming response creation with upstreamRes.body ReadableStream
      assert.ok(
        routeSrc.includes("new NextResponse(upstreamRes.body, {"),
        "NextResponse must stream upstreamRes.body directly without arrayBuffer buffering"
      );

      // Verify status preservation (e.g. 206 Partial Content)
      assert.ok(
        routeSrc.includes("status: upstreamRes.status,"),
        "NextResponse must preserve upstreamRes.status"
      );

      // Verify all required streaming headers are forwarded
      const requiredHeaders = [
        "content-type",
        "content-length",
        "content-range",
        "accept-ranges",
        "cache-control",
      ];

      for (const h of requiredHeaders) {
        assert.ok(
          routeSrc.includes(`"${h}"`),
          `route.ts must forward header: ${h}`
        );
      }
    });
  });

  describe("Call Intelligence & Drawer Integration", () => {
    test("CallDrawer connects to authenticated recording stream endpoint and supports playback controls", () => {
      const drawerSrc = fs.readFileSync(
        path.resolve("src/components/dashboard/views/CallDrawer.tsx"),
        "utf8"
      );

      assert.ok(
        drawerSrc.includes("callsApi.getRecordingStreamUrl(orgId, callId)"),
        "CallDrawer must use authenticated streaming URL from callsApi"
      );
      assert.ok(
        drawerSrc.includes("handleSeek"),
        "CallDrawer must implement handleSeek for audio range scrubbing"
      );
      assert.ok(
        drawerSrc.includes("transcripts.map("),
        "CallDrawer must map and render transcript turns"
      );
      assert.ok(
        drawerSrc.includes("AI Executive Summary"),
        "CallDrawer must render AI Executive Summary"
      );
    });

    test("callsApi provides authenticated stream URL helper", () => {
      const apiSrc = fs.readFileSync(
        path.resolve("src/lib/api/callsApi.ts"),
        "utf8"
      );

      assert.ok(
        apiSrc.includes("getRecordingStreamUrl:"),
        "callsApi must expose getRecordingStreamUrl"
      );
      assert.ok(
        apiSrc.includes("/api/backend/organizations/"),
        "Stream URL must route via BFF /api/backend"
      );
      assert.ok(
        apiSrc.includes("/recording/stream"),
        "Stream URL must point to /recording/stream endpoint"
      );
    });
  });
});
