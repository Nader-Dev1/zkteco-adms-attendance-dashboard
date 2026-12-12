import { createHash } from "node:crypto";
import { NextResponse } from "next/server";
import { companySessionCookie, hashPassword, issueCompanySession } from "@/lib/company-auth";
import { getDb } from "@/lib/db";

export const runtime = "nodejs";

export async function POST(request: Request) {
  let body: { token?: unknown; password?: unknown };
  try { body = await request.json(); } catch { return NextResponse.json({ error: "?????? ????? ??? ?????." }, { status: 400 }); }
  if (typeof body.token !== "string" || typeof body.password !== "string") return NextResponse.json({ error: "???? ??????? ?? ???? ?????? ??? ?????." }, { status: 400 });
  if (body.password.length < 10 || body.password.length > 128) return NextResponse.json({ error: "???? ?????? ???? ???? 10 ???? ??? ?????." }, { status: 400 });
  const tokenHash = createHash("sha256").update(body.token).digest("hex");
  const db = getDb();
  try {
    const inviteResult = await db.execute({
      sql: `SELECT i.id, i.company_id, i.user_id, u.role FROM user_invitations i JOIN users u ON u.id=i.user_id AND u.company_id=i.company_id
            JOIN companies c ON c.id=i.company_id WHERE i.token_hash=? AND i.used_at IS NULL AND i.expires_at > datetime('now') AND c.status='active' AND u.status='invited'`,
      args: [tokenHash],
    });
    const invite = inviteResult.rows[0];
    if (!invite) return NextResponse.json({ error: "???? ??????? ????? ?? ??????. ???? ?? ???? ?????? ????? ???? ?????." }, { status: 400 });
    const claimed = await db.execute({ sql: `UPDATE user_invitations SET used_at=datetime('now') WHERE id=? AND used_at IS NULL AND expires_at > datetime('now')`, args: [invite.id] });
    if (Number(claimed.rowsAffected) !== 1) return NextResponse.json({ error: "?? ??????? ???? ??????? ??????." }, { status: 409 });
    const passwordHash = hashPassword(body.password);
    const updated = await db.execute({ sql: `UPDATE users SET password_hash=?, status='active', updated_at=datetime('now') WHERE id=? AND company_id=? AND status='invited'`, args: [passwordHash, invite.user_id, invite.company_id] });
    if (Number(updated.rowsAffected) !== 1) return NextResponse.json({ error: "???? ????? ???? ??????." }, { status: 409 });
    const session = issueCompanySession(String(invite.user_id), String(invite.company_id), String(invite.role));
    const response = NextResponse.json({ ok: true });
    response.cookies.set(companySessionCookie, session.value, { httpOnly: true, secure: process.env.NODE_ENV === "production", sameSite: "lax", path: "/", maxAge: session.maxAge });
    return response;
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ??????." }, { status: 503 });
  }
}
