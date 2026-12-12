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
      sql: `SELECT b.id, b.name, b.code, b.city, b.address, b.timezone, b.status, b.created_at,
            (SELECT COUNT(*) FROM employees e WHERE e.branch_id=b.id AND e.company_id=b.company_id AND e.deleted_at IS NULL) AS employees_count,
            (SELECT COUNT(*) FROM devices d WHERE d.branch_id=b.id AND d.company_id=b.company_id AND d.deleted_at IS NULL) AS devices_count
            FROM branches b JOIN companies c ON c.id=b.company_id
            WHERE b.company_id=? AND b.deleted_at IS NULL AND c.status='active' ORDER BY b.created_at ASC`,
      args: [session.companyId],
    });
    return NextResponse.json({ branches: result.rows });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ??????." }, { status: 503 });
  }
}

export async function POST(request: Request) {
  const session = await getCompanySession();
  if (!session) return NextResponse.json({ error: "????? ??? ????? ??????." }, { status: 401 });
  if (!(["company_admin", "hr"].includes(session.role))) return NextResponse.json({ error: "??? ???? ?????? ?????? ???." }, { status: 403 });
  let body: Record<string, unknown>;
  try { body = await request.json(); } catch { return NextResponse.json({ error: "?????? ????? ??? ?????." }, { status: 400 }); }
  const name = typeof body.name === "string" ? body.name.trim() : "";
  const code = typeof body.code === "string" ? body.code.trim().toUpperCase().replace(/[^A-Z0-9_-]/g, "").slice(0, 24) : "";
  const city = typeof body.city === "string" ? body.city.trim() : "";
  const address = typeof body.address === "string" ? body.address.trim() : "";
  const timezone = typeof body.timezone === "string" ? body.timezone : "Asia/Riyadh";
  if (name.length < 2 || name.length > 120) return NextResponse.json({ error: "??? ????? ?????." }, { status: 400 });
  if (!code) return NextResponse.json({ error: "???? ????? ?????? ????? ??????? ?????????? ?? ???????." }, { status: 400 });
  const id = randomUUID();
  try {
    await getDb().execute({
      sql: `INSERT INTO branches (id, company_id, name, code, city, address, timezone) VALUES (?, ?, ?, ?, ?, ?, ?)`,
      args: [id, session.companyId, name, code, city || null, address || null, timezone],
    });
    return NextResponse.json({ branch: { id, name, code, city: city || null, address: address || null, timezone, status: "active", employees_count: 0, devices_count: 0 } }, { status: 201 });
  } catch (error) {
    const message = error instanceof Error ? error.message : "???? ????? ?????.";
    return NextResponse.json({ error: message.includes("UNIQUE") ? "??? ????? ?????? ?????? ?? ?????." : message }, { status: message.includes("UNIQUE") ? 409 : 503 });
  }
}
