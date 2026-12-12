import { NextResponse } from "next/server";
import { getCompanySession } from "@/lib/company-auth";
import { getDb } from "@/lib/db";

export const runtime = "nodejs";

export async function GET() {
  const session = await getCompanySession();
  if (!session) return NextResponse.json({ error: "????? ??? ????? ??????." }, { status: 401 });
  try {
    const result = await getDb().execute({
      sql: `SELECT c.id, c.name, c.slug, c.plan, c.timezone, u.name AS admin_name, u.email AS admin_email,
            (SELECT COUNT(*) FROM branches b WHERE b.company_id=c.id AND b.deleted_at IS NULL) AS branches_count,
            (SELECT COUNT(*) FROM employees e WHERE e.company_id=c.id AND e.deleted_at IS NULL) AS employees_count,
            (SELECT COUNT(*) FROM devices d WHERE d.company_id=c.id AND d.deleted_at IS NULL) AS devices_count
            FROM companies c JOIN users u ON u.company_id=c.id WHERE c.id=? AND u.id=? AND u.status='active' AND c.status='active'`,
      args: [session.companyId, session.userId],
    });
    if (!result.rows[0]) return NextResponse.json({ error: "????? ????? ??? ?????." }, { status: 403 });
    return NextResponse.json({ workspace: result.rows[0], role: session.role });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ????? ?????." }, { status: 503 });
  }
}
