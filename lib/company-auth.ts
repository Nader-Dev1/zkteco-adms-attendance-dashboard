import { createHmac, randomBytes, scryptSync, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";
import { getDb } from "@/lib/db";

const cookieName = "zigtech_company_session";
const duration = 60 * 60 * 12;
const secret = () => {
  const value = process.env.SESSION_SECRET;
  if (!value || value.length < 32) throw new Error("SESSION_SECRET must contain at least 32 characters.");
  return value;
};
const signature = (payload: string) => createHmac("sha256", secret()).update(payload).digest("base64url");

export type CompanySession = { userId: string; companyId: string; role: string; exp: number };

export function hashPassword(password: string) {
  const salt = randomBytes(16).toString("hex");
  const hash = scryptSync(password, salt, 64).toString("hex");
  return `scrypt$${salt}$${hash}`;
}

export function checkPassword(password: string, encoded: string | null) {
  if (!encoded) return false;
  const [algorithm, salt, hash] = encoded.split("$");
  if (algorithm !== "scrypt" || !salt || !hash) return false;
  const expected = Buffer.from(hash, "hex");
  const actual = scryptSync(password, salt, expected.length);
  return expected.length === actual.length && timingSafeEqual(expected, actual);
}

export function issueCompanySession(userId: string, companyId: string, role: string) {
  const exp = Math.floor(Date.now() / 1000) + duration;
  const payload = Buffer.from(JSON.stringify({ userId, companyId, role, exp })).toString("base64url");
  return { value: `${payload}.${signature(payload)}`, maxAge: duration };
}

export function validCompanySession(value?: string): CompanySession | null {
  if (!value) return null;
  const [payload, sig] = value.split(".");
  if (!payload || !sig) return null;
  const expected = Buffer.from(signature(payload));
  const actual = Buffer.from(sig);
  if (expected.length !== actual.length || !timingSafeEqual(expected, actual)) return null;
  try {
    const session = JSON.parse(Buffer.from(payload, "base64url").toString("utf8")) as CompanySession;
    return session.userId && session.companyId && session.role && session.exp > Date.now() / 1000 ? session : null;
  } catch { return null; }
}

export async function getCompanySession() {
  const jar = await cookies();
  const session = validCompanySession(jar.get(cookieName)?.value);
  if (!session) return null;
  try {
    const result = await getDb().execute({
      sql: `SELECT 1 FROM users u JOIN companies c ON c.id=u.company_id
            WHERE u.id=? AND u.company_id=? AND u.role=? AND u.status='active' AND c.status='active' LIMIT 1`,
      args: [session.userId, session.companyId, session.role],
    });
    return result.rows.length ? session : null;
  } catch { return null; }
}

export const companySessionCookie = cookieName;
