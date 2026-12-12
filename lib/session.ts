import { createHmac, timingSafeEqual } from "node:crypto";
import { cookies } from "next/headers";

const cookieName = "zigtech_admin_session";
const lifetimeSeconds = 60 * 60 * 12;

function secret() {
  const value = process.env.SESSION_SECRET;
  if (!value || value.length < 32) throw new Error("SESSION_SECRET must contain at least 32 characters.");
  return value;
}

function sign(value: string) {
  return createHmac("sha256", secret()).update(value).digest("base64url");
}

export function verifyPassword(email: string, password: string) {
  const expectedEmail = process.env.ADMIN_EMAIL?.trim().toLowerCase();
  const expectedPassword = process.env.ADMIN_PASSWORD;
  if (!expectedEmail || !expectedPassword) throw new Error("Set ADMIN_EMAIL and ADMIN_PASSWORD before signing in.");
  const emailOk = email.trim().toLowerCase() === expectedEmail;
  const provided = Buffer.from(password);
  const expected = Buffer.from(expectedPassword);
  const passwordOk = provided.length === expected.length && timingSafeEqual(provided, expected);
  return emailOk && passwordOk;
}

export function createSession() {
  const expiresAt = Math.floor(Date.now() / 1000) + lifetimeSeconds;
  const payload = Buffer.from(JSON.stringify({ role: "platform_admin", exp: expiresAt })).toString("base64url");
  return { value: `${payload}.${sign(payload)}`, expiresAt };
}

export function validSession(value?: string) {
  if (!value) return false;
  const [payload, signature] = value.split(".");
  if (!payload || !signature) return false;
  const expected = Buffer.from(sign(payload));
  const actual = Buffer.from(signature);
  if (actual.length !== expected.length || !timingSafeEqual(actual, expected)) return false;
  try {
    const session = JSON.parse(Buffer.from(payload, "base64url").toString("utf8"));
    return session.role === "platform_admin" && Number(session.exp) > Math.floor(Date.now() / 1000);
  } catch {
    return false;
  }
}

export async function isPlatformAdmin() {
  const jar = await cookies();
  return validSession(jar.get(cookieName)?.value);
}

export const sessionCookie = cookieName;
export const sessionDuration = lifetimeSeconds;
