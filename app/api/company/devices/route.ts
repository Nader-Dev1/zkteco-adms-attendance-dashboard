import { createHash, randomBytes, randomUUID } from "node:crypto";
import { NextResponse } from "next/server";
import { getCompanySession } from "@/lib/company-auth";
import { getDb } from "@/lib/db";

export const runtime = "nodejs";

const protocols = new Set(["zkteco_adms", "hikvision_isup", "hikvision_isapi", "manual"]);

export async function GET() {
  const session = await getCompanySession();
  if (!session) return NextResponse.json({ error: "???? ????? ?????? ??? ??????." }, { status: 401 });
  try {
    const result = await getDb().execute({
      sql: `SELECT d.id, d.serial_number, d.name, d.model, d.protocol, d.last_seen_at, d.status, d.branch_id,
            b.name AS branch_name, b.code AS branch_code
            FROM devices d LEFT JOIN branches b ON b.id=d.branch_id AND b.company_id=d.company_id
            JOIN companies c ON c.id=d.company_id
            WHERE d.company_id=? AND d.deleted_at IS NULL AND c.status='active' ORDER BY d.created_at DESC`,
      args: [session.companyId],
    });
    return NextResponse.json({ devices: result.rows });
  } catch (error) {
    return NextResponse.json({ error: error instanceof Error ? error.message : "???? ????? ???????." }, { status: 503 });
  }
}

export async function POST(request: Request) {
  const session = await getCompanySession();
  if (!session) return NextResponse.json({ error: "???? ????? ?????? ??? ??????." }, { status: 401 });
  if (!["company_admin", "hr"].includes(session.role)) return NextResponse.json({ error: "?? ???? ?????? ????? ???????." }, { status: 403 });
  let body: Record<string, unknown>;
  try { body = await request.json(); } catch { return NextResponse.json({ error: "???? ????? ??? ?????." }, { status: 400 }); }
  const serialNumber = typeof body.serialNumber === "string" ? body.serialNumber.trim() : "";
  const name = typeof body.name === "string" ? body.name.trim() : "";
  const model = typeof body.model === "string" ? body.model.trim() : "";
  const branchId = typeof body.branchId === "string" ? body.branchId.trim() : "";
  const protocol = typeof body.protocol === "string" ? body.protocol : "";
  if (serialNumber.length < 2 || serialNumber.length > 100) return NextResponse.json({ error: "???? ????? ???????? ??????." }, { status: 400 });
  if (!branchId) return NextResponse.json({ error: "???? ?????." }, { status: 400 });
  if (!protocols.has(protocol)) return NextResponse.json({ error: "??? ????? ??? ?????." }, { status: 400 });
  const db = getDb();
  try {
    const branch = await db.execute({ sql: `SELECT id, name, code FROM branches WHERE id=? AND company_id=? AND deleted_at IS NULL AND status='active'`, args: [branchId, session.companyId] });
    if (!branch.rows.length) return NextResponse.json({ error: "????? ??? ????? ?? ??? ???." }, { status: 400 });
    const id = randomUUID();
    const ingestToken = `zt_${randomBytes(32).toString("base64url")}`;
    await db.batch([
      { sql: `INSERT INTO devices (id, company_id, branch_id, serial_number, name, model, protocol) VALUES (?, ?, ?, ?, ?, ?, ?)`, args: [id, session.companyId, branchId, serialNumber, name || null, model || null, protocol] },
      { sql: `INSERT INTO device_api_keys (id, company_id, device_id, token_hash) VALUES (?, ?, ?, ?)`, args: [randomUUID(), session.companyId, id, createHash("sha256").update(ingestToken).digest("hex")] },
    ], "write");
    return NextResponse.json({ device: { id, serial_number: serialNumber, name: name || null, model: model || null, protocol, status: "offline", branch_id: branchId, branch_name: branch.rows[0].name, branch_code: branch.rows[0].code }, ingestToken }, { status: 201 });
  } catch (error) {
    const message = error instanceof Error ? error.message : "???? ??? ??????.";
    return NextResponse.json({ error: message.includes("UNIQUE") ? "??? ????? ???????? ???? ??????." : message }, { status: message.includes("UNIQUE") ? 409 : 503 });
  }
}
