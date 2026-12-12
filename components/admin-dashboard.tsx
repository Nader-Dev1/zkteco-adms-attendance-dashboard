"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";

type Company = { id: string; name: string; slug: string; email: string | null; admin_email: string | null; admin_status: string | null; plan: string; status: string; branches_count: number; employees_count: number; devices_count: number; created_at: string };

export default function AdminDashboard() {
  const [authenticated, setAuthenticated] = useState<boolean | null>(null);
  const [companies, setCompanies] = useState<Company[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [showCreate, setShowCreate] = useState(false);
  const [activationUrl, setActivationUrl] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setError("");
    try {
      const response = await fetch("/api/companies", { cache: "no-store" });
      const body = await response.json();
      if (response.status === 401) { setAuthenticated(false); return; }
      if (!response.ok) throw new Error(body.error || "تعذر تحميل بيانات الشركات.");
      setAuthenticated(true);
      setCompanies(body.companies as Company[]);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "حدث خطأ أثناء تحميل بيانات الشركات."); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { void load(); }, [load]);

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setError("");
    const form = new FormData(event.currentTarget);
    try {
      const response = await fetch("/api/auth/login", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ email: form.get("email"), password: form.get("password") }) });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || "تعذر تسجيل الدخول.");
      setAuthenticated(true); await load();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "تعذر تسجيل الدخول."); }
    finally { setBusy(false); }
  }

  async function createCompany(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setError(""); setNotice("");
    const form = new FormData(event.currentTarget);
    const payload = Object.fromEntries(form.entries());
    try {
      const response = await fetch("/api/companies", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload) });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || "تعذر إنشاء الشركة.");
      setCompanies(current => [body.company as Company, ...current]);
      setActivationUrl(new URL(body.activationPath, window.location.origin).toString());
      setNotice(\`تم إنشاء \${body.company.name}. رابط تفعيل مسؤول الشركة جاهز، وصلاحيته لمدة 7 أيام.\`);
      setShowCreate(false);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "تعذر إنشاء الشركة."); }
    finally { setBusy(false); }
  }

  async function logout() {
    await fetch("/api/auth/logout", { method: "POST" });
    setAuthenticated(false); setCompanies([]);
  }

  if (loading) return <main className="center-screen"><div className="loader-card"><span className="brand-mark">ZT</span><strong>جارٍ تجهيز لوحة التحكم</strong><span className="spinner" /></div></main>;
  if (!authenticated) return <main className="login-screen"><section className="login-card"><div className="login-brand"><span className="brand-mark">ZT</span><span><b>ZIGTech</b><small>TIME ATTENDANCE · PLATFORM</small></span></div><div className="eyebrow">منصة الإدارة</div><h1>مرحبًا بك مجددًا</h1><p className="muted">سجّل الدخول لإدارة الشركات والفروع وأجهزة الحضور.</p><form className="form" onSubmit={login}><label>البريد الإلكتروني<input name="email" type="email" autoComplete="username" required /></label><label>كلمة المرور<input name="password" type="password" autoComplete="current-password" required /></label>{error && <p className="error-message" role="alert">{error}</p>}<button className="button primary full" disabled={busy}>{busy ? "جارٍ تسجيل الدخول…" : "تسجيل الدخول"}</button></form><p className="login-foot">هذه المساحة مخصصة لمسؤول المنصة فقط.</p></section></main>;

  const active = companies.filter(company => company.status === "active").length;
  const employees = companies.reduce((sum, company) => sum + Number(company.employees_count || 0), 0);
  const devices = companies.reduce((sum, company) => sum + Number(company.devices_count || 0), 0);
  return <main className="app-shell" dir="rtl">
    <aside className="sidebar"><div className="side-brand login-brand"><span className="brand-mark">ZT</span><span><b>ZIGTech</b><small>إدارة المنصة</small></span></div><div className="side-label">القائمة الرئيسية</div><div className="side-link selected"><span>▦</span>نظرة عامة</div><div className="side-link disabled"><span>⌂</span>الشركات</div><div className="side-link disabled"><span>⚙</span>الإعدادات</div><div className="side-bottom"><div className="admin-profile"><span className="avatar">A</span><span><b>مسؤول المنصة</b><small>مدير النظام</small></span></div><button className="button ghost" onClick={logout}>تسجيل الخروج</button></div></aside>
    <section className="main-area"><header className="topbar"><div><span className="eyebrow">لوحة الإدارة</span><h1>إدارة الشركات والعملاء</h1></div><div className="top-actions"><span className="live-dot">النظام يعمل</span><button className="button primary" onClick={() => { setError(""); setShowCreate(true); }}>+ إضافة شركة</button></div></header>
      <div className="content"><div className="welcome-row"><div><h2>أهلًا بك في لوحة التحكم</h2><p>تابع الشركات والفروع والموظفين وأجهزة الحضور من مكان واحد.</p></div><span className="date-chip">منصة الحضور والانصراف السحابية</span></div>
        {error && <div className="notice error-message" role="alert">{error}<button onClick={() => setError("")}>إغلاق</button></div>}
        {notice && <div className="notice success-message"><span>{notice}{activationUrl && <code className="invite-link">{activationUrl}</code>}</span><div className="notice-actions">{activationUrl && <button className="copy-invite" onClick={() => void navigator.clipboard.writeText(activationUrl)}>نسخ رابط التفعيل</button>}<button onClick={() => { setNotice(""); setActivationUrl(""); }}>إغلاق</button></div></div>}
        <div className="stats-grid"><article className="stat-card"><div className="stat-icon blue">▦</div><span>إجمالي الشركات</span><strong>{companies.length}</strong><small>عدد الشركات المسجلة</small></article><article className="stat-card"><div className="stat-icon green">✓</div><span>شركات نشطة</span><strong>{active}</strong><small>حسابات فعّالة</small></article><article className="stat-card"><div className="stat-icon purple">♙</div><span>الموظفون</span><strong>{employees}</strong><small>عبر كل الشركات</small></article><article className="stat-card"><div className="stat-icon orange">▣</div><span>أجهزة الحضور</span><strong>{devices}</strong><small>الأجهزة المسجلة</small></article></div>
        <section className="panel"><div className="panel-heading"><div><h2>الشركات المسجلة</h2><p>إدارة حسابات الشركات ومتابعة إعداداتها من هنا.</p></div><button className="button secondary" onClick={() => void load()}>تحديث البيانات</button></div><div className="table-scroll"><table><thead><tr><th>الشركة</th><th>البريد الإلكتروني</th><th>الباقة</th><th>الفروع</th><th>الموظفون</th><th>الأجهزة</th><th>الحالة</th></tr></thead><tbody>{companies.map(company => <tr key={company.id}><td><div className="company-cell"><span className="company-avatar">{company.name.slice(0, 1)}</span><span><b>{company.name}</b><small>{company.slug}</small></span></div></td><td dir="ltr">{company.admin_email || "-"}{company.admin_status === "invited" && <small className="sub-status">بانتظار التفعيل</small>}</td><td><span className={\`plan-pill \${company.plan}\`}>{planLabel(company.plan)}</span></td><td>{company.branches_count}</td><td>{company.employees_count}</td><td>{company.devices_count}</td><td><span className="status-pill">{company.status === "active" ? "نشطة" : company.status}</span></td></tr>)}{!companies.length && <tr><td colSpan={7} className="empty-state"><span>▦</span><b>لا توجد شركات حتى الآن</b><small>ابدأ بإضافة أول شركة لإعداد النظام.</small><button className="button primary" onClick={() => setShowCreate(true)}>إضافة شركة</button></td></tr>}</tbody></table></div><div className="table-footer"><span>عدد الشركات: {companies.length}</span><span>بيانات محدثة لحظيًا</span></div></section>
        <footer className="app-footer"><span>ZIGTech Time Attendance</span><span>نظام إدارة الحضور والانصراف</span></footer>
      </div>
    </section>
    {showCreate && <div className="modal-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setShowCreate(false); }}><section className="modal" role="dialog" aria-modal="true" aria-labelledby="create-company-title"><div className="modal-head"><div><span className="eyebrow">إعداد عميل جديد</span><h2 id="create-company-title">إضافة شركة</h2><p className="muted modal-copy">أنشئ مساحة الشركة وأضف الفرع الأول ومسؤول الحساب.</p></div><button className="close-button" onClick={() => setShowCreate(false)} aria-label="إغلاق">×</button></div><form className="form create-form" onSubmit={createCompany}><label>اسم الشركة *<input name="name" required minLength={2} maxLength={120} autoFocus /></label><label>باقة الاشتراك<select name="plan" defaultValue="trial"><option value="trial">تجريبية</option><option value="starter">أساسية</option><option value="business">أعمال</option><option value="enterprise">مؤسسات</option></select></label><label>البريد الإلكتروني<input name="email" type="email" /></label><label>رقم الهاتف<input name="phone" type="tel" /></label><label>اسم مسؤول الشركة *<input name="companyAdminName" required minLength={2} /></label><label>بريد المسؤول *<input name="companyAdminEmail" type="email" required /></label><label>اسم الفرع الأول *<input name="branchName" required minLength={2} defaultValue="الفرع الرئيسي" /></label><label>مدينة الفرع<input name="branchCity" defaultValue="الرياض" /></label><label>الدولة<input name="country" defaultValue="المملكة العربية السعودية" /></label><label>المنطقة الزمنية<select name="timezone" defaultValue="Asia/Riyadh"><option value="Asia/Riyadh">الرياض (UTC+3)</option><option value="Africa/Cairo">القاهرة (UTC+2)</option><option value="Asia/Dubai">دبي (UTC+4)</option></select></label><div className="modal-actions wide"><button type="button" className="button secondary" onClick={() => setShowCreate(false)}>إلغاء</button><button className="button primary" disabled={busy}>{busy ? "جارٍ إنشاء الشركة…" : "إنشاء الشركة"}</button></div></form></section></div>}
  </main>;
}

function planLabel(plan: string) { return ({ trial: "تجريبية", starter: "أساسية", business: "أعمال", enterprise: "مؤسسات" } as Record<string, string>)[plan] || plan; }
