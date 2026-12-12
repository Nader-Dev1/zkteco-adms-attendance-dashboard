import { NextResponse } from "next/server";
import { createSession, sessionCookie, sessionDuration, verifyPassword } from "@/lib/session";

export async function POST(request: Request) {
  let body: { email?: unknown; password?: unknown };
  try { body = await request.json(); } catch { return NextResponse.json({ error: "?????? ????? ??? ?????." }, { status: 400 }); }
  if (typeof body.email !== "string" || typeof body.password !== "string") {
    return NextResponse.json({ error: "???? ?????? ?????????? ????? ??????." }, { status: 400 });
  }
  try {
    if (!verifyPassword(body.email, body.password)) return NextResponse.json({ error: "?????? ?????? ??? ?????." }, { status: 401 });
    const session = createSession();
    const response = NextResponse.json({ ok: true });
    response.cookies.set(sessionCookie, session.value, {
      httpOnly: true, secure: process.env.NODE_ENV === "production", sameSite: "lax",
      path: "/", maxAge: sessionDuration,
    });
    return response;
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ??????." }, { status: 503 });
  }
}
