"""Who may do what in Staff Attendance. A person is a row of `users`: Owner, HR or Branch manager. A branch manager sees
their own office only, and never salaries."""

ROLE_NAME = {"owner": "Owner", "hr": "HR", "branch_manager": "Branch manager"}
CAN = {
    "owner": {"view", "review", "staff_edit", "staff_add", "leave", "holidays", "leave_types", "offices", "users", "settings", "excel",
              "log", "salary", "features", "roster"},
    "hr": {"view", "review", "staff_edit", "staff_add", "leave", "holidays", "leave_types", "excel", "log", "salary", "features", "roster"},
    "branch_manager": {"view", "review", "staff_add", "leave", "excel", "roster"},
}
# staff_add  = add / remove / add back staff, their team, the welcome, Excel import (a branch manager: own office only)
# staff_edit = also shifts, which are company-wide: Owner / HR only


class Ctx:
    """One signed-in person for one request.

    branch_id: the only office a branch manager may see (-1 = no office given yet, so nothing); None = every office.
    view:      the office an Owner / HR picked to look at, None = all.
    by:        how the change log names them, "Priya (HR)".
    welcomes:  how the welcome message went for each person added in this request, "sent" / "failed" (admin.add_staff).
    later:     set to [] by who adds many people at once: they are collected here for welcome.send_all instead."""

    def __init__(self, user: dict, company: dict, view: int | None = None):
        self.user, self.company, self.view = user, company, view
        self.branch_id = (user.get("branch_id") or -1) if user["role"] == "branch_manager" else None
        self.by = f"{user['name']} ({ROLE_NAME[user['role']]})"
        self.welcomes: list[str] = []
        self.later: list[dict] | None = None

    def can(self, what: str) -> bool:
        return what in CAN[self.user["role"]]

    def pay_ok(self) -> bool:
        """Salary for this person now: Owner / HR, and the company has not switched salary off (Features)."""
        return self.can("salary") and self.company.get("salary_on") != 0

    def rights(self) -> set[str]:
        """What the page may offer them now."""
        return CAN[self.user["role"]] - (set() if self.pay_ok() else {"salary"})
