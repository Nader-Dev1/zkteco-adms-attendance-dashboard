import { createHash, randomUUID, timingSafeEqual } from "node:crypto";
import { NextResponse } from "next/server";
import { getDb } from "@/lib/db";

export const runtime = "nodejs";

type IncomingEvent = { employeeCode?: unknown; occurredAt?: unknown; eventType?: unknown; verifyMode?: unknown };

export async function POST(request: Request) {
  const bearer = request.headers.get("authorization")?.match(/^Bearer\s+(.+)$/i)?.[1]?.trim();
  if (!bearer || bearer.length < 30 || bearer.length > 200) return NextResponse.json({ error: "????? ?????? ????? ?? ??? ????." }, { status: 401 });
  let body: { events?: unknown };
  try { body = await request.json(); } catch { return NextResponse.json({ error: "???? JSON ??? ?????." }, { status: 400 }); }
  if (!Array.isArray(body.events) || body.events.length < 1 || body.events.length > 250) return NextResponse.json({ error: "???? ?? 1 ??? 250 ???? ?? ?????." }, { status: 400 });

  try {
    const db = getDb();
    const digest = createHash("sha256").update(bearer).digest("hex");
    const keyResult = await db.execute({
      sql: `SELECT k.company_id, k.device_id, k.token_hash FROM device_api_keys k JOIN devices d ON d.id=k.device_id AND d.company_id=k.company_id JOIN companies c ON c.id=k.company_id WHERE k.token_hash=? AND k.revoked_at IS NULL AND d.deleted_at IS NULL AND d.status!='disabled' AND c.status='active' LIMIT 1`,
      args: [digest],
    });
    const key = keyResult.rows[0];
    const expected = key ? Buffer.from(String(key.token_hash), "hex") : Buffer.alloc(32);
    const actual = Buffer.from(digest, "hex");
    if (!key || expected.length !== actual.length || !timingSafeEqual(expected, actual)) return NextResponse.json({ error: "????? ?????? ??? ???? ?? ?? ??????." }, { status: 401 });

    const companyId = String(key.company_id);
    const deviceId = String(key.device_id);
    const parsed: Array<{ code: string; at: string; type: string; verifyMode: string | null }> = [];
    for (const item of body.events as IncomingEvent[]) {
      const code = typeof item?.employeeCode === "string" ? item.employeeCode.trim() : "";
      const dateValue = typeof item?.occurredAt === "string" ? item.occurredAt.trim() : "";
      const timestamp = Date.parse(dateValue);
      if (!code || code.length > 40 || !dateValue || !Number.isFinite(timestamp) || !/[zZ]|[+-]\d\d:\d\d$/.test(dateValue)) return NextResponse.json({ error: "?? ???? ????? employeeCode ?????? ?????? ISO 8601 ????? ????? ?????." }, { status: 400 });
      const type = typeof item.eventType === "string" ? item.eventType.trim().slice(0, 40) : "punch";
      const verifyMode = typeof item.verifyMode === "string" ? item.verifyMode.trim().slice(0, 40) : null;
      parsed.push({ code, at: new Date(timestamp).toISOString(), type: type || "punch", verifyMode });
    }
    const uniqueCodes = [...new Set(parsed.map(event => event.code))];
    const employees = await db.execute({
      sql: `SELECT id, employee_code FROM employees WHERE company_id=? AND status='active' AND deleted_at IS NULL AND employee_code IN (${uniqueCodes.map(() => "?").join(",")})`,
      args: [companyId, ...uniqueCodes],
    });
    const employeeIds = new Map(employees.rows.map(employee => [String(employee.employee_code), String(employee.id)]));
    let inserted = 0;
    let unknownEmployees = 0;
    for (const event of parsed) {
      const employeeId = employeeIds.get(event.code);
      if (!employeeId) { unknownEmployees++; continue; }
      const result = await db.execute({
        sql: `INSERT OR IGNORE INTO attendance_events (id, company_id, employee_id, device_id, occurred_at, event_type, verify_mode) VALUES (?, ?, ?, ?, ?, ?, ?)`,
        args: [randomUUID(), companyId, employeeId, deviceId, event.at, event.type, event.verifyMode],
      });
      inserted += Number(result.rowsAffected || 0);
    }
    await db.execute({ sql: `UPDATE devices SET last_seen_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'), status='online', updated_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND company_id=?`, args: [deviceId, companyId] });
    return NextResponse.json({ accepted: parsed.length, inserted, duplicates: parsed.length - inserted - unknownEmployees, unknownEmployees });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ??????? ???????." }, { status: 503 });
  }
}
