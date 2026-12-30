import { NextRequest, NextResponse } from "next/server";

const rawBase =
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  "http://127.0.0.1:8001";
const BACKEND_BASE_URL = rawBase.replace(/\/api\/v1\/?$/, "");

export async function GET(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  const { path } = await context.params;
  const subPath = (path || []).join("/");
  const targetUrl = `${BACKEND_BASE_URL}/api/v1/public/demo/${subPath}`;

  try {
    const res = await fetch(targetUrl, {
      method: "GET",
      headers: {
        Accept: "application/json",
        "X-Forwarded-For": request.headers.get("x-forwarded-for") || "",
      },
      cache: "no-store",
    });
    const data = await res.json();
    return NextResponse.json(data, { status: res.status });
  } catch {
    return NextResponse.json(
      {
        success: false,
        message: "Live outbound demo service is temporarily unreachable.",
      },
      { status: 503 }
    );
  }
}

export async function POST(
  request: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  const { path } = await context.params;
  const subPath = (path || []).join("/");
  const targetUrl = `${BACKEND_BASE_URL}/api/v1/public/demo/${subPath}`;

  try {
    const body = await request.json();
    const res = await fetch(targetUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        "X-Forwarded-For": request.headers.get("x-forwarded-for") || "",
      },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    return NextResponse.json(data, { status: res.status });
  } catch {
    return NextResponse.json(
      {
        success: false,
        message: "Could not submit live outbound demo request at this time.",
      },
      { status: 503 }
    );
  }
}

