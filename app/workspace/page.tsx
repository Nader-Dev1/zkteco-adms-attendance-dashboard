"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";

type Workspace = { id: string; name: string; slug: string; plan: string; timezone: string; admin_name: string; admin_email: string; branches_count: number; employees_count: number; devices_count: number };
type Branch = { id: string; name: string; code: string; city: string | null; address?: string | null; timezone: string | null; status: string; employees_count: number; devices_count: number };
type Employee = { id: string; employee_code: string; name: string; email: string | null; phone: string | null; department: string | null; status: string; branch_id: string; branch_name: string };

export default function WorkspacePage() {
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [branches, setBranches] = useState<Branch[]>([]);
  const [showBranchForm, setShowBranchForm] = useState(false);
  const [employees, setEmployees] = useState<Employee[]>([]);
  const [showEmployeeForm, setShowEmployeeForm] = useState(false);

  const load = useCallback(async () => {
    setError("");
    try {
      const response = await fetch("/api/company/me", { cache: "no-store" });
      const body = await response.json();
      if (response.status === 401) { setWorkspace(null); return; }
      if (!response.ok) throw new Error(body.error || "???? ????? ????? ?????.");
      setWorkspace(body.workspace as Workspace);
      const branchResponse = await fetch("/api/company/branches", { cache: "no-store" });
      const branchBody = await branchResponse.json();
      if (!branchResponse.ok) throw new Error(branchBody.error || "???? ????? ??????.");
      setBranches(branchBody.branches as Branch[]);
      const employeeResponse = await fetch("/api/company/employees", { cache: "no-store" });
      const employeeBody = await employeeResponse.json();
      if (!employeeResponse.ok) throw new Error(employeeBody.error || "???? ????? ????????.");
      setEmployees(employeeBody.employees as Employee[]);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "???? ??????? ???????."); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { void load(); }, [load]);

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setError("");
    const form = new FormData(event.currentTarget);
    try {
      const response = await fetch("/api/company/login", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ company: form.get("company"), email: form.get("email"), password: form.get("password") }) });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || "???? ????? ??????.");
      await load();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "???? ????? ??????."); }
    finally { setBusy(false); }
  }

  async function logout() { await fetch("/api/company/logout", { method: "POST" }); setWorkspace(null); }

  async function addBranch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setError("");
    const form = new FormData(event.currentTarget);
    try {
      const response = await fetch("/api/company/branches", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(Object.fromEntries(form.entries())) });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || "???? ????? ?????.");
      setBranches(current => [...current, body.branch as Branch]); setShowBranchForm(false);
      setWorkspace(current => current ? { ...current, branches_count: current.branches_count + 1 } : current);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "???? ????? ?????."); }
    finally { setBusy(false); }
  }

  async function addEmployee(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setError("");
    const form = new FormData(event.currentTarget);
    try {
      const response = await fetch("/api/company/employees", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(Object.fromEntries(form.entries())) });
      const body = await response.json();
      if (!response.ok) throw new Error(body.error || "???? ????? ??????.");
      setEmployees(current => [...current, body.employee as Employee]); setShowEmployeeForm(false);
      setWorkspace(current => current ? { ...current, employees_count: current.employees_count + 1 } : current);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "???? ????? ??????."); }
    finally { setBusy(false); }
  }

  if (loading) return <main className="center-screen"><div className="loader-card"><span className="brand-mark">ZT</span><strong>???? ????? ????? ?????</strong><span className="spinner" /></div></main>;
  if (!workspace) return <main className="login-screen"><section className="login-card">
    <div className="login-brand"><span className="brand-mark">ZT</span><span><b>ZIGTech</b><small>TIME ATTENDANCE � COMPANY</small></span></div>
    <div className="eyebrow">????? ???????</div><h1>???? ????? ?????</h1><p className="muted">?????? ???? ?????? ?????? ????? ??????.</p>
    <form className="form" onSubmit={login}>
      <label>???? ??????<input name="company" autoComplete="organization" placeholder="slug-company" required /></label>
      <label>?????? ??????????<input name="email" type="email" autoComplete="username" placeholder="admin@company.com" required /></label>
      <label>???? ??????<input name="password" type="password" autoComplete="current-password" required /></label>
      {error && <p className="error-message" role="alert">{error}</p>}
      <button className="button primary full" disabled={busy}>{busy ? "???? ??????." : "????? ??????"}</button>
    </form>
    <p className="login-foot">??? ???? ???? ???? ??????? ???? ????? ?? ???? ??????.</p>
  </section></main>;

  return <main className="workspace-shell">
    <header className="workspace-top"><div className="login-brand"><span className="brand-mark">ZT</span><span><b>ZIGTech</b><small>TIME ATTENDANCE</small></span></div><div className="workspace-identity"><span>{workspace.name}</span><button className="button secondary" onClick={logout}>????? ??????</button><a className="button primary" href="/workspace/operations">??????? ???????</a></div></header>
    <section className="workspace-content"><div className="workspace-welcome"><div><div className="eyebrow">????? ??????</div><h1>?????? {workspace.admin_name}</h1><p>?? ????? ????? ??? {workspace.name}. ????? ?????? ????????? ????? ?????.</p><span className="slug-chip">????? ?????? ?????? <code dir="ltr">{workspace.slug}</code><button onClick={() => void navigator.clipboard.writeText(workspace.slug)}>???</button></span></div><span className="plan-pill trial">?????: {workspace.plan === "trial" ? "???????" : workspace.plan}</span></div>
      <div className="stats-grid"><article className="stat-card"><div className="stat-icon blue"></div><span>??????</span><strong>{workspace.branches_count}</strong><small>????? ??????? ????</small></article><article className="stat-card"><div className="stat-icon purple">?</div><span>????????</span><strong>{workspace.employees_count}</strong><small>???? ??????? ??????</small></article><article className="stat-card"><div className="stat-icon green">?</div><span>????? ??????</span><strong>{workspace.devices_count}</strong><small>???? ??????? ?? ?????? ???????</small></article><article className="stat-card"><div className="stat-icon orange">?</div><span>??????? ???????</span><strong className="timezone-value">{workspace.timezone}</strong><small>?????? ???? ??????</small></article></div>
      <section className="panel next-panel"><div className="panel-heading"><div><h2>????? ????? ?????</h2><p>?? ????? ???? ???? ?????? ?????? ???????. ????? ????? ?????? ??? ???????.</p></div><span className="status-pill">? ?????? ???</span></div><div className="setup-steps"><div className="setup-step done"><span>�</span><b>????? ??????</b><small>?????</small></div><div className="setup-step done"><span>�</span><b>????? ??????</b><small>{workspace.admin_email}</small></div><div className="setup-step done"><span>�</span><b>????? ???????</b><small>???? ???????</small></div><div className="setup-step"><span>4</span><b>???????? ????????</b><small>?????? ???????</small></div></div></section>
      <section className="panel branch-panel"><div className="panel-heading"><div><h2>???? ??????</h2><p>?????? ????? ???? ?????? ???.</p></div><button className="button primary" onClick={() => setShowBranchForm(true)}>+ ????? ???</button></div>
        {error && <p className="workspace-error" role="alert">{error}</p>}
        <div className="table-scroll"><table><thead><tr><th>?????</th><th>?????</th><th>???????</th><th>????????</th><th>???????</th><th>??????</th></tr></thead><tbody>
          {branches.map(branch => <tr key={branch.id}><td><b>{branch.name}</b></td><td><code>{branch.code}</code></td><td>{branch.city || "-"}</td><td>{branch.employees_count}</td><td>{branch.devices_count}</td><td><span className="status-pill">? ???</span></td></tr>)}
          {!branches.length && <tr><td colSpan={6} className="empty-state">?? ???? ???? ?????.</td></tr>}
        </tbody></table></div>
      </section>
      <section className="panel branch-panel employee-panel"><div className="panel-heading"><div><h2>????????</h2><p>??? ?????? ?????? ??????? ????? ????? ??????.</p></div><button className="button primary" onClick={() => setShowEmployeeForm(true)} disabled={!branches.length}>+ ????? ????</button></div>
        {error && <p className="workspace-error" role="alert">{error}</p>}
        <div className="table-scroll"><table><thead><tr><th>??????</th><th>?????</th><th>?????</th><th>?????</th><th>??????</th><th>??????</th></tr></thead><tbody>
          {employees.map(employee => <tr key={employee.id}><td><b>{employee.name}</b></td><td><code>{employee.employee_code}</code></td><td>{employee.branch_name || "-"}</td><td>{employee.department || "-"}</td><td dir="ltr" className="email-cell">{employee.email || "-"}</td><td><span className="status-pill">? ???</span></td></tr>)}
          {!employees.length && <tr><td colSpan={6} className="empty-state">?? ??? ????? ?????? ???.</td></tr>}
        </tbody></table></div>
      </section>
    </section>
    {showBranchForm && <div className="modal-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setShowBranchForm(false); }}><section className="modal" role="dialog" aria-modal="true" aria-labelledby="branch-title"><div className="modal-head"><div><span className="eyebrow">????? ??????</span><h2 id="branch-title">????? ???</h2></div><button className="close-button" onClick={() => setShowBranchForm(false)} aria-label="?????">x</button></div><form className="form create-form" onSubmit={addBranch}><label className="wide">??? ????? *<input name="name" required minLength={2} maxLength={120} autoFocus /></label><label>??? ????? *<input name="code" required pattern="[A-Za-z0-9_-]+" maxLength={24} placeholder="JED-01" /></label><label>???????<input name="city" /></label><label className="wide">???????<input name="address" /></label><label className="wide">??????? ???????<select name="timezone" defaultValue={workspace.timezone}><option value="Asia/Riyadh">?????? (UTC+3)</option><option value="Africa/Cairo">??????? (UTC+2)</option><option value="Asia/Dubai">??? (UTC+4)</option></select></label><div className="modal-actions wide"><button type="button" className="button secondary" onClick={() => setShowBranchForm(false)}>?????</button><button className="button primary" disabled={busy}>{busy ? "???? ?????." : "??? ?????"}</button></div></form></section></div>}
    {showEmployeeForm && <div className="modal-backdrop" role="presentation" onMouseDown={event => { if (event.target === event.currentTarget) setShowEmployeeForm(false); }}><section className="modal" role="dialog" aria-modal="true" aria-labelledby="employee-title"><div className="modal-head"><div><span className="eyebrow">????? ????????</span><h2 id="employee-title">????? ????</h2></div><button className="close-button" onClick={() => setShowEmployeeForm(false)} aria-label="?????">x</button></div><form className="form create-form" onSubmit={addEmployee}><label>??? ?????? *<input name="name" required minLength={2} maxLength={120} autoFocus /></label><label>??? ?????? *<input name="employeeCode" required maxLength={40} placeholder="EMP-001" /></label><label className="wide">????? *<select name="branchId" required defaultValue=""><option value="" disabled>???? ?????</option>{branches.map(branch => <option key={branch.id} value={branch.id}>{branch.name} � {branch.code}</option>)}</select></label><label>?????<input name="department" /></label><label>??????<input name="email" type="email" /></label><label>??? ??????<input name="phone" type="tel" /></label><div className="modal-actions wide"><button type="button" className="button secondary" onClick={() => setShowEmployeeForm(false)}>?????</button><button className="button primary" disabled={busy}>{busy ? "???? ?????." : "??? ??????"}</button></div></form></section></div>}
  </main>;
}
