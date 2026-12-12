import { randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import { getCompanySession } from "@/lib/company-auth";
import { getDb } from "@/lib/db";

export const runtime = "nodejs";

export async function GET() {
  const session = await getCompanySession();
  if (!session) return NextResponse.json({ error: "???? ????? ?????? ??? ??????." }, { status: 401 });
  try {
    const result = await getDb().execute({ sql: `SELECT id, name, start_time, end_time, grace_minutes, workdays, status FROM shifts WHERE company_id=? AND status='active' ORDER BY name COLLATE NOCASE`, args: [session.companyId] });
    return NextResponse.json({ shifts: result.rows });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ????????." }, { status: 503 });
  }
}

export async function POST(request: Request) {
  const session = await getCompanySession();
  if (!session) return NextResponse.json({ error: "???? ????? ?????? ??? ??????." }, { status: 401 });
  if (!["company_admin", "hr"].includes(session.role)) return NextResponse.json({ error: "?? ???? ?????? ????? ????????." }, { status: 403 });
  let body: Record<string, unknown>;
  try { body = await request.json(); } catch { return NextResponse.json({ error: "???? ????? ??? ?????." }, { status: 400 }); }
  const name = typeof body.name === "string" ? body.name.trim() : "";
  const startTime = typeof body.startTime === "string" ? body.startTime : "";
  const endTime = typeof body.endTime === "string" ? body.endTime : "";
  const graceMinutes = Number(body.graceMinutes ?? 0);
  const workdays = Array.isArray(body.workdays) ? body.workdays.map(Number) : [0, 1, 2, 3, 4];
  if (name.length < 2 || name.length > 100) return NextResponse.json({ error: "??? ??????? ?????." }, { status: 400 });
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(startTime) || !/^([01]\d|2[0-3]):[0-5]\d$/.test(endTime)) return NextResponse.json({ error: "???? ??? ????? ?????? ??????." }, { status: 400 });
  if (!Number.isInteger(graceMinutes) || graceMinutes < 0 || graceMinutes > 240) return NextResponse.json({ error: "?????? ??? ?? ???? ??? 0 ?240 ?????." }, { status: 400 });
  if (!workdays.length || workdays.some(day => !Number.isInteger(day) || day < 0 || day > 6)) return NextResponse.json({ error: "???? ????? ??? ?????." }, { status: 400 });
  const id = randomUUID();
  try {
    await getDb().execute({ sql: `INSERT INTO shifts (id, company_id, name, start_time, end_time, grace_minutes, workdays) VALUES (?, ?, ?, ?, ?, ?, ?)`, args: [id, session.companyId, name, startTime, endTime, graceMinutes, JSON.stringify([...new Set(workdays)].sort())] });
    return NextResponse.json({ shift: { id, name, start_time: startTime, end_time: endTime, grace_minutes: graceMinutes, workdays: JSON.stringify([...new Set(workdays)].sort()), status: "active" } }, { status: 201 });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ??? ???????." }, { status: 503 });
  }
}
