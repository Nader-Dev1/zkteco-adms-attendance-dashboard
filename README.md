# ZIGTech Time Attendance

SaaS foundation for ZIGTech attendance management. The current slice includes platform-admin sign-in, company provisioning, one-time admin activation, company login, and company-scoped branch and employee directories.

## Run locally

1. Install Node.js 20 or newer.
2. Create a Turso database and an auth token.
3. Copy `.env.example` to `.env.local` and set the database URL, token, platform-admin email/password, and a random `SESSION_SECRET` of at least 32 characters.
4. Install packages and initialize the database:

   ```sh
   npm install
   npm run db:migrate
   npm run dev
   ```

5. Open `http://localhost:3000` and sign in with the `ADMIN_EMAIL` and `ADMIN_PASSWORD` values.

The migration is safe to rerun. It creates the tenant, invitation, user, branch, employee, device, device-ingest key, shift, attendance-event, leave, and audit-log tables and indexes. It does not add sample companies or employees. When the platform admin creates a company, the page returns a one-time activation link for the first company administrator; copy and send it to them manually. The link expires after seven days. Email delivery will be added with the notification service.

## Company operations

After a company administrator signs in, open **Devices & attendance** from the company workspace. The operations screen supports branch-bound device registration, shifts, and a daily first/last-punch CSV report in the company timezone.

Device registration issues a one-time bearer key for a trusted gateway. A gateway can post normalized events to `POST /api/device/events` with `Authorization: Bearer <device-key>` and a JSON body like:

```json
{
  "events": [
    { "employeeCode": "EMP-001", "occurredAt": "2026-12-12T08:01:00+03:00", "eventType": "punch", "verifyMode": "fingerprint" }
  ]
}
```

The endpoint accepts 1-250 events per request, maps employee codes inside the device's own company, ignores duplicate punches, and rejects unknown or revoked keys. Keep the key only in the trusted gateway; it is shown once when the device is created.

Registration is not the same as a live device connection. ZKTeco ADMS devices need the public server address and device-side ADMS settings configured. Hikvision ISUP devices need a compatible ISUP server/SDK for the exact model; Hikvision ISAPI may instead require a model-specific polling connector. A gateway must translate the vendor protocol into the normalized endpoint above. Do not point a device directly at the JSON endpoint unless its firmware supports this request format.

## Deploy to Vercel

Import this project into Vercel, add the same environment variables to the Production environment, and deploy. Run `npm run db:migrate` once against the production Turso database before opening the app. Keep the Turso auth token, admin password, and session secret in environment variables; do not commit `.env.local`.

## Tenant isolation

Tenant-owned tables carry `company_id`; child records use foreign keys, company-scoped unique keys, and company-leading indexes. Every tenant API must authenticate a company user and derive `company_id` from that authenticated session. Never accept a tenant ID from an untrusted request as the authorization boundary. The current platform-admin endpoints are restricted to the signed platform-admin session.

## Next implementation slices

1. Add employee import/editing, shifts, device registration, and ADMS ingestion.
2. Add tenant roles and scoped pages for HR and branch managers.
3. Calculate attendance and leave, then add exports and subscription/billing controls.
