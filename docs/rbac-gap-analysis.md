# Access control: gap analysis

Scope: every web view, the REST API, the admin site and the data model, checked against who is meant to see and do what.

## Roles

| Role | Comes from | Can |
|---|---|---|
| Employee | An employee record that has not ended | Their own leave, timesheets, balances and activity |
| Manager | Has direct reports | Decide for direct reports; see their team |
| Delegate | An approval delegation in force today | Decide for the delegator's direct reports, in the window |
| HR | Group `HR` (approve-any permissions) | Decide for anyone except themselves; company-wide figures |
| Auditor | Group `Auditor` (`audit.view_auditevent`) | Read the audit log and every event |
| Administrator | `is_staff` | Use the admin site (view-only on workflow records) |

Roles are derived (`people/roles.py`), never stored separately, so a label cannot drift from real authority. Enforcement stays in `people/permissions.py` and the service layer.

## Findings

| # | Severity | Gap | Resolution |
|---|---|---|---|
| 1 | High | Leave attachments (medical certificates) were served from `/media/` to anyone with the URL, including signed-out users, whenever `DEBUG` was on | Uploads are no longer served directly. `leave:attachment` and `GET /api/v1/leave/requests/{id}/attachment/` allow only the employee and those who may decide on the request |
| 2 | High | The admin site could edit leave requests, timesheets (status and entries) and delegations, skipping approval rules, the balance ledger and the audit trail | Those three are view-only in admin, even for superusers |
| 3 | High | The permission that let HR approve for everyone was Django's `change_*`, which also grants admin-site editing. One grant meant two very different powers | Dedicated `approve_any_leaverequest` and `approve_any_timesheet` permissions; the `HR` group carries them |
| 4 | High | Employees whose employment had ended kept full access to the web app, API and audit log | `Employee.is_employed()` gates the web decorator, the API permission and the audit log |
| 5 | Medium | Changing an employee's manager (which decides who approves for them) was not audited | Recorded as `employee.manager_changed` with the old and new manager |
| 6 | Medium | Manual ledger adjustments in admin were not audited | Recorded as `leave.adjusted` |
| 7 | Medium | Reporting lines could form loops (A manages B, B manages A), so two people could approve each other | `Employee.clean()` rejects self-management and loops |
| 8 | Medium | Team leave page showed every peer's leave type, including sick leave | Peers see "Away". Type is shown to the employee and their approvers |
| 9 | Medium | Cancel view redirected to any `next` value (open redirect) | Only same-host targets are followed |
| 10 | Low | Dashboard approval counts ignored HR's company-wide authority, so they disagreed with the approvals pages | One shared rule (`approvable_by`) now drives both |
| 11 | Low | Team leave page ignored delegated reports | Includes reports covered through an active delegation |
| 12 | Low | No Auditor or HR roles existed, so those powers were hand-assigned per user | `HR` and `Auditor` groups are created on migrate; demo users `hr` and `auditor` added |

## Already sound

- Nobody can decide on their own items, for any basis.
- Approval authority is checked in the service layer, so the web app and the API cannot diverge.
- Items outside a user's visibility return 404 from the API rather than confirming they exist.
- Audit events are append-only, and the audit admin is read-only.
- The audit trail records the basis (manager, delegate, permission) of every decision.

## Residual risks, not addressed here

- **Web login has no lockout.** Only the token endpoint is rate limited. Add something like `django-axes` before exposing the app.
- **API tokens never expire.** They are revoked by `DELETE /auth/token/` or by deleting the token. Consider expiry or rotation.
- **No MFA** for any role, including HR and administrators.
- **Superusers** can still grant themselves any permission, and edit users and groups. That is inherent to Django admin; keep the number small.
- **Uploaded files** sit on local disk under `media/`. In production keep that directory outside the web server's document root.
- **Deactivating the login** of a former employee remains a manual step. The dashboard flags these accounts for administrators.
