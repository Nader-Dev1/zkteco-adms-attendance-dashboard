import { createHash, randomBytes, randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import { getDb } from "@/lib/db";
import { isPlatformAdmin } from "@/lib/session";

export const runtime = "nodejs";

export async function GET() {
  if (!(await isPlatformAdmin())) return NextResponse.json({ error: "???? ????? ???? ??????." }, { status: 401 });
  try {
    const db = getDb();
    const result = await db.execute(`
      SELECT c.id, c.name, c.slug, c.email, c.phone, c.country, c.timezone, c.status,
             c.plan, c.created_at,
             (SELECT u.email FROM users u WHERE u.company_id=c.id AND u.role='company_admin' AND u.deleted_at IS NULL ORDER BY u.created_at ASC LIMIT 1) AS admin_email,
             (SELECT u.status FROM users u WHERE u.company_id=c.id AND u.role='company_admin' AND u.deleted_at IS NULL ORDER BY u.created_at ASC LIMIT 1) AS admin_status,
             (SELECT COUNT(*) FROM branches b WHERE b.company_id = c.id AND b.deleted_at IS NULL) AS branches_count,
             (SELECT COUNT(*) FROM employees e WHERE e.company_id = c.id AND e.deleted_at IS NULL) AS employees_count,
             (SELECT COUNT(*) FROM devices d WHERE d.company_id = c.id AND d.deleted_at IS NULL) AS devices_count
      FROM companies c WHERE c.deleted_at IS NULL ORDER BY c.created_at DESC
    `);
    return NextResponse.json({ companies: result.rows });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ???????." }, { status: 503 });
  }
}

export async function POST(request: Request) {
  if (!(await isPlatformAdmin())) return NextResponse.json({ error: "???? ????? ???? ??????." }, { status: 401 });
  let body: Record<string, unknown>;
  try { body = await request.json(); } catch { return NextResponse.json({ error: "?????? ????? ??? ?????." }, { status: 400 }); }
  const name = typeof body.name === "string" ? body.name.trim() : "";
  const email = typeof body.email === "string" ? body.email.trim().toLowerCase() : "";
  const phone = typeof body.phone === "string" ? body.phone.trim() : "";
  const country = typeof body.country === "string" ? body.country.trim() : "";
  const timezone = typeof body.timezone === "string" ? body.timezone.trim() : "Asia/Riyadh";
  const companyAdminName = typeof body.companyAdminName === "string" ? body.companyAdminName.trim() : "";
  const companyAdminEmail = typeof body.companyAdminEmail === "string" ? body.companyAdminEmail.trim().toLowerCase() : "";
  const branchName = typeof body.branchName === "string" ? body.branchName.trim() : "";
  const branchCity = typeof body.branchCity === "string" ? body.branchCity.trim() : "";
  const plan = typeof body.plan === "string" && ["trial", "starter", "business", "enterprise"].includes(body.plan) ? body.plan : "trial";
  if (name.length < 2 || name.length > 120) return NextResponse.json({ error: "??? ?????? ????? (?? ????? ??? 120)." }, { status: 400 });
  if (email && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return NextResponse.json({ error: "???? ?????? ?????????? ??? ?????." }, { status: 400 });
  if (companyAdminName.length < 2) return NextResponse.json({ error: "???? ??? ???? ??????." }, { status: 400 });
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(companyAdminEmail)) return NextResponse.json({ error: "???? ?????? ?????? ????? ??????." }, { status: 400 });
  if (branchName.length < 2) return NextResponse.json({ error: "???? ??? ????? ???????." }, { status: 400 });
  const slugBase = name.normalize("NFKD").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 36) || "company";
  const id = randomUUID();
  const branchId = randomUUID();
  const adminId = randomUUID();
  const slug = `${slugBase}-${id.slice(0, 6)}`;
  const inviteToken = randomBytes(32).toString("base64url");
  const inviteHash = createHash("sha256").update(inviteToken).digest("hex");
  const db = getDb();
  try {
    await db.batch([
      { sql: `INSERT INTO companies (id, name, slug, email, phone, country, timezone, status, plan) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)`, args: [id, name, slug, email || null, phone || null, country || "Saudi Arabia", timezone, plan] },
      { sql: `INSERT INTO branches (id, company_id, name, code, city, timezone) VALUES (?, ?, ?, 'HQ', ?, ?)`, args: [branchId, id, branchName, branchCity || null, timezone] },
      { sql: `INSERT INTO users (id, company_id, name, email, role, status) VALUES (?, ?, ?, ?, 'company_admin', 'invited')`, args: [adminId, id, companyAdminName, companyAdminEmail] },
      { sql: `INSERT INTO user_invitations (id, company_id, user_id, token_hash, expires_at) VALUES (?, ?, ?, ?, datetime('now', '+7 days'))`, args: [randomUUID(), id, adminId, inviteHash] },
    ], "write");
    return NextResponse.json({ company: { id, name, slug, email: email || null, phone: phone || null, country: country || "Saudi Arabia", timezone, status: "active", plan, branches_count: 1, employees_count: 0, devices_count: 0, admin_email: companyAdminEmail, admin_status: "invited" }, admin: { name: companyAdminName, email: companyAdminEmail }, activationPath: `/activate?token=${inviteToken}` }, { status: 201 });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ??????." }, { status: 503 });
  }
}
