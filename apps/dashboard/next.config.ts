import type { NextConfig } from "next";

// Security headers for every page and API route. No Content-Security-Policy yet: the
// Razorpay checkout and Meta embedded-signup SDKs load third-party scripts and frames, so
// a CSP needs its own allowlist and testing before it can be switched on.
const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "SAMEORIGIN" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Strict-Transport-Security", value: "max-age=31536000; includeSubDomains" },
  { key: "Permissions-Policy", value: "camera=(), geolocation=(), microphone=(self), payment=(self \"https://checkout.razorpay.com\")" },
  { key: "Cross-Origin-Opener-Policy", value: "same-origin-allow-popups" },
];

const nextConfig: NextConfig = {
  output: "standalone",
  // Do not advertise the framework, and never ship browser source maps in production.
  poweredByHeader: false,
  productionBrowserSourceMaps: false,
  typescript: {
    ignoreBuildErrors: false,
  },
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
  async rewrites() {
    return [
      { source: "/overview", destination: "/dashboard" },
      { source: "/agents", destination: "/dashboard/agents" },
      { source: "/calls", destination: "/dashboard/call-history" },
      { source: "/calls/live", destination: "/dashboard/calls" },
      { source: "/knowledge", destination: "/dashboard/knowledge" },
      { source: "/leads", destination: "/dashboard/contacts" },
      { source: "/phone-numbers", destination: "/dashboard/phone-numbers" },
      { source: "/settings", destination: "/dashboard/settings" },
    ];
  },
};

export default nextConfig;
