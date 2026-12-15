import { NextResponse } from "next/server";

export function GET(): NextResponse {
  return NextResponse.json({
    code: 0,
    message: "ok",
    data: {
      status: "healthy",
      service: "alphalynx-web",
      timestamp: new Date().toISOString(),
    },
  });
}
