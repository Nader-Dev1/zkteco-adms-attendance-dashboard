import { randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import { getCompanySession } from "@/lib/company-auth";
import { getDb } from "@/lib/db";

export const runtime = "nodejs";

export async function GET() {
  const session = await getCompanySession();
  if (!session) return NextResponse.json({ error: "????? ??? ????? ??????." }, { status: 401 });
  try {
    const result = await getDb().execute({
      sql: `SELECT e.id, e.employee_code, e.name, e.email, e.phone, e.department, e.status, e.hired_at,
            b.id AS branch_id, b.name AS branch_name FROM employees e LEFT JOIN branches b ON b.id=e.branch_id AND b.company_id=e.company_id
            JOIN companies c ON c.id=e.company_id WHERE e.company_id=? AND e.deleted_at IS NULL AND c.status='active' ORDER BY e.name COLLATE NOCASE`,
      args: [session.companyId],
    });
    return NextResponse.json({ employees: result.rows });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ????????." }, { status: 503 });
  }
}

export async function POST(request: Request) {
  const session = await getCompanySession();
  if (!session) return NextResponse.json({ error: "????? ??? ????? ??????." }, { status: 401 });
  if (!["company_admin", "hr"].includes(session.role)) return NextResponse.json({ error: "??? ???? ?????? ?????? ????." }, { status: 403 });
  let body: Record<string, unknown>;
  try { body = await request.json(); } catch { return NextResponse.json({ error: "?????? ????? ??? ?????." }, { status: 400 }); }
  const employeeCode = typeof body.employeeCode === "string" ? body.employeeCode.trim() : "";
  const name = typeof body.name === "string" ? body.name.trim() : "";
  const branchId = typeof body.branchId === "string" ? body.branchId.trim() : "";
  const email = typeof body.email === "string" ? body.email.trim().toLowerCase() : "";
  const phone = typeof body.phone === "string" ? body.phone.trim() : "";
  const department = typeof body.department === "string" ? body.department.trim() : "";
  if (employeeCode.length < 1 || employeeCode.length > 40) return NextResponse.json({ error: "???? ??? ???? ????." }, { status: 400 });
  if (name.length < 2 || name.length > 120) return NextResponse.json({ error: "??? ?????? ?????." }, { status: 400 });
  if (!branchId) return NextResponse.json({ error: "???? ??? ??????." }, { status: 400 });
  if (email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return NextResponse.json({ error: "???? ?????? ?????????? ??? ?????." }, { status: 400 });
  const db = getDb();
  try {
    const branch = await db.execute({ sql: `SELECT id FROM branches WHERE id=? AND company_id=? AND deleted_at IS NULL AND status='active'`, args: [branchId, session.companyId] });
    if (!branch.rows.length) return NextResponse.json({ error: "????? ??? ????? ?? ????? ?????." }, { status: 400 });
    const id = randomUUID();
    await db.execute({ sql: `INSERT INTO employees (id, company_id, branch_id, employee_code, name, email, phone, department) VALUES (?, ?, ?, ?, ?, ?, ?, ?)`, args: [id, session.companyId, branchId, employeeCode, name, email || null, phone || null, department || null] });
    const branchResult = await db.execute({ sql: `SELECT name FROM branches WHERE id=? AND company_id=?`, args: [branchId, session.companyId] });
    return NextResponse.json({ employee: { id, employee_code: employeeCode, name, email: email || null, phone: phone || null, department: department || null, status: "active", branch_id: branchId, branch_name: branchResult.rows[0]?.name } }, { status: 201 });
  } catch (error) {
    const message = error instanceof Error ? error.message : "???? ????? ??????.";
    return NextResponse.json({ error: message.includes("UNIQUE") ? "??? ?????? ?????? ?????? ???? ??????." : message }, { status: message.includes("UNIQUE") ? 409 : 503 });
  }
}
