import { NextResponse, type NextRequest } from "next/server";

/**
 * 后台管理面板独立域名安全中间件：
 * - 若配置 ADMIN_IP_ALLOWLIST（逗号分隔 IP / 前缀），严格校验来源 IP 白名单
 * - 注入管理后台安全响应头
 */
export function isIpAllowed(clientIp: string, allowlistRaw: string | undefined): boolean {
  if (!allowlistRaw || allowlistRaw.trim() === "") {
    return true;
  }
  const allowed = allowlistRaw
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  if (allowed.length === 0) {
    return true;
  }
  const normalized = clientIp.replace(/^::ffff:/, "").trim();
  return allowed.some((entry) =>
    entry.endsWith("*") ? normalized.startsWith(entry.slice(0, -1)) : normalized === entry
  );
}

export function middleware(request: NextRequest): NextResponse {
  if (request.nextUrl.pathname === "/api/health") {
    return NextResponse.next();
  }

  const forwarded = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  const realIp = request.headers.get("x-real-ip")?.trim();
  const clientIp = forwarded || realIp || "127.0.0.1";

  if (!isIpAllowed(clientIp, process.env.ADMIN_IP_ALLOWLIST)) {
    return new NextResponse(
      JSON.stringify({
        code: 40301,
        message: "Access denied: IP address not in admin allowlist",
        data: { ip: clientIp },
      }),
      {
        status: 403,
        headers: { "content-type": "application/json" },
      }
    );
  }

  const res = NextResponse.next();
  res.headers.set("X-Frame-Options", "DENY");
  res.headers.set("X-Content-Type-Options", "nosniff");
  res.headers.set("Referrer-Policy", "same-origin");
  return res;
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
