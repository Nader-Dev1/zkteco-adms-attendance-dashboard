import { NextResponse } from "next/server";
import { getCompanySession } from "@/lib/company-auth";
import { getDb } from "@/lib/db";

export const runtime = "nodejs";

function localDate(date: Date, timezone: string) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
}

function localMidnightUtc(date: string, timezone: string) {
  const [year, month, day] = date.split("-").map(Number);
  const target = Date.UTC(year, month - 1, day);
  let guess = target;
  for (let index = 0; index < 3; index++) {
    const parts = new Intl.DateTimeFormat("en-US", { timeZone: timezone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" }).formatToParts(new Date(guess));
    const values = Object.fromEntries(parts.map(part => [part.type, part.value]));
    const represented = Date.UTC(Number(values.year), Number(values.month) - 1, Number(values.day), Number(values.hour), Number(values.minute), Number(values.second));
    guess += target - represented;
  }
  return new Date(guess);
}

export async function GET(request: Request) {
  const session = await getCompanySession();
  if (!session) return NextResponse.json({ error: "???? ????? ?????? ??? ??????." }, { status: 401 });
  try {
    const db = getDb();
    const company = await db.execute({ sql: `SELECT timezone FROM companies WHERE id=? AND status='active'`, args: [session.companyId] });
    const timezone = String(company.rows[0]?.timezone || "Asia/Riyadh");
    const query = new URL(request.url).searchParams;
    const date = query.get("date") || localDate(new Date(), timezone);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) return NextResponse.json({ error: "???? ??????? ??? ?? ???? YYYY-MM-DD." }, { status: 400 });
    const start = localMidnightUtc(date, timezone);
    const [year, month, day] = date.split("-").map(Number);
    const nextDate = new Date(Date.UTC(year, month - 1, day + 1)).toISOString().slice(0, 10);
    const end = localMidnightUtc(nextDate, timezone);
    const result = await db.execute({
      sql: `SELECT e.id AS employee_id, e.employee_code, e.name AS employee_name, e.department,
            b.name AS branch_name, MIN(a.occurred_at) AS first_punch, MAX(a.occurred_at) AS last_punch,
            COUNT(a.id) AS punch_count
            FROM employees e
            LEFT JOIN attendance_events a ON a.employee_id=e.id AND a.company_id=e.company_id AND a.occurred_at>=? AND a.occurred_at<?
            LEFT JOIN branches b ON b.id=e.branch_id AND b.company_id=e.company_id
            WHERE e.company_id=? AND e.deleted_at IS NULL AND e.status='active'
            GROUP BY e.id, e.employee_code, e.name, e.department, b.name
            ORDER BY b.name COLLATE NOCASE, e.name COLLATE NOCASE`,
      args: [start.toISOString(), end.toISOString(), session.companyId],
    });
    return NextResponse.json({ date, timezone, attendance: result.rows });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ????? ??????." }, { status: 503 });
  }
}
