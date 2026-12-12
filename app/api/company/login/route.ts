import { NextResponse } from "next/server";
import { checkPassword, companySessionCookie, issueCompanySession } from "@/lib/company-auth";
import { getDb } from "@/lib/db";

export const runtime = "nodejs";

export async function POST(request: Request) {
  let body: { email?: unknown; password?: unknown; company?: unknown };
  try { body = await request.json(); } catch { return NextResponse.json({ error: "?????? ????? ??? ?????." }, { status: 400 }); }
  if (typeof body.email !== "string" || typeof body.password !== "string" || typeof body.company !== "string") return NextResponse.json({ error: "???? ???? ?????? ??????? ????? ??????." }, { status: 400 });
  try {
    const result = await getDb().execute({
      sql: `SELECT u.id, u.company_id, u.role, u.password_hash FROM users u JOIN companies c ON c.id=u.company_id
            WHERE c.slug=? AND lower(u.email)=lower(?) AND u.status='active' AND c.status='active' LIMIT 1`,
      args: [body.company.trim(), body.email.trim()],
    });
    const user = result.rows[0];
    if (!user || !checkPassword(body.password, user.password_hash ? String(user.password_hash) : null)) return NextResponse.json({ error: "?????? ?????? ??? ?????." }, { status: 401 });
    const session = issueCompanySession(String(user.id), String(user.company_id), String(user.role));
    const response = NextResponse.json({ ok: true });
    response.cookies.set(companySessionCookie, session.value, { httpOnly: true, secure: process.env.NODE_ENV === "production", sameSite: "lax", path: "/", maxAge: session.maxAge });
    return response;
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ??????." }, { status: 503 });
  }
}
