# New Head setup on Windows

The incoming Head Study Prefect starts with a fresh copy of Service Weave. The outgoing Head shares the [GitHub repository](https://github.com/JackyLi10777/Study-Prefect-Duty-Roster-System) and any school-approved commit. Existing records stay with the school's designated custodian.

## Copy this prompt into your AI agent

Use an agent with local terminal access on the new PC. Copy only the text in the box.

```text
Set up Service Weave for the incoming Head Study Prefect on this Windows x64 PC. Install the code and start with an empty site. Leave the previous site untouched.

1. Use a new PowerShell window opened from the Start menu, free of site or practice settings. Leave any practice folder intact. Check Git and standard 64-bit CPython 3.15. Use a new local folder outside cloud sync. Clone https://github.com/JackyLi10777/Study-Prefect-Duty-Roster-System.git from main. If the school supplied a release commit, use that exact revision. Verify the origin, record the full commit SHA and read AGENTS.md and docs/HEAD_HANDOVER.md at that revision.
2. Review the setup scripts and lock files. Run these PowerShell commands one at a time from the repository root. If py is unavailable, use the verified Python 3.15 executable for the first command.
   py -3.15 -I -m venv .venv
   .\.venv\Scripts\python.exe -I -B scripts\install_windows.py
   .\.venv\Scripts\python.exe -I -B scripts\prepare_new_head.py
3. Require exit code 0 after each command. Confirm pip check passed. Look for LOCAL_EMPTY, writeReady true and anonymousHome 403. Report checkedDataTables as the number of tables inspected and confirm every value in counts is zero. Confirm the temporary server stopped and git status --porcelain is empty.

Do not import data, backups, accounts, keys or .env files. Keep practice mode, external access and messaging off. Do not grant roles or change any live service. If a prerequisite is missing, the target already exists or a check fails, preserve it and report the next safe step. Keep authentication and hash verification enabled.

Report the commit, local folder, Python version and observed results without personal data or secrets. List school sign-in, Head activation and launch approval separately as pending.
```

## What to expect

- **Install** uses the public source, a new virtual environment and [hash-checked wheels](https://pip.pypa.io/en/stable/topics/secure-installs/). The installer builds the pinned NiceGUI package locally with its built-in Python JSON backend. It retains the upstream code and licence files.
- **Prepare** runs a temporary server on this PC, checks write readiness and confirms that anonymous visitors must sign in. After the server stops, it checks every data table and verifies the default Study Prefects team. `LOCAL_EMPTY` confirms a fresh local site. `checkedDataTables` shows how many tables were checked for records. `counts` lists the main results. The database stays in `data/runtime/`.
- **If two setup windows are open**, only one can create the site. Check the result in the first window. Leave the folder intact if setup was interrupted.
- **On an existing installation**, keep the folder intact. Do not rerun setup there, delete records or copy a working directory between devices. Use a separate clone for a rehearsal.

## Before the first school login

`LOCAL_EMPTY` leaves the server stopped. The school confirms the sign-in route, backup custodian, time zone and term dates. With the default UTC setting, the term changes at 08:00 in Hong Kong.

1. Ask the school's authorised operator to [set up the first Head](#first-head-setup-for-the-operator). Use the same school sign-in for your duties and Head workbench.
2. Open `/members` with your school account. Under **Check your Head appointment**, check your name, class and term. If the appointment is missing or incorrect, ask the operator to check the details before you confirm. Signing in again cannot promote an existing member account.
3. Choose **Confirm activation**. For an upcoming term, the receipt shows when Head access begins. From that date, open **Head workbench** and **Accounts and access → Account sign-in and permissions**.

### First Head setup for the operator

**Before installation.** Check the appointment, term and school email with the school. The identity administrator matches that address to the designated person's verified [Member Access identity](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/). Use the [Access issuer and user ID](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/application-token/) with the site's `federated_subject` function to set `SING_YIN_INITIAL_HEAD_SUBJECT` in protected configuration before building the school bundle. Keep those values out of Git, chats and agent prompts. If the school cannot verify the identity, stop here.

**After the school installation creates its empty database.** Check the database path against the installation record. The local `LOCAL_EMPTY` check and practice mode each use separate data. Leave those copies in place. The installer does not start a maintenance session. Continue only in the school's approved loopback maintenance session with exclusive access to the new school database. Keep sign-in checks enabled on the school gateway.

1. In `/prefects`, add the designated person and select the Head role. Choose the current or next school year and save. Check the name, class, role and term.
2. Select **Set up school email**. In `/members/setup`, select the same person, enter the school address and choose **Check email**. Review the person and term, then **Confirm and save**. Check the saved address and backup status. If the result is unclear, check **Mapped** before trying again. A wrong first link needs a controlled correction. The account still awaits activation.
3. Match the saved address and term to the appointment and verified sign-in above. Resolve any mismatch before activation. End maintenance before starting the approved, protected service for the Head's check. Record the version, operator, time and result. School approval for live use is separate.

If the first sign-in asks you to check the appointment, verify the school identity, saved email, role and dates. If the role was missed, end the signed session and stop the service before returning to exclusive maintenance. Correct the role on the original entry, keeping the verified email. End maintenance and have the Head sign in again to review the appointment.

## Set up the team

In **Prefect list and questionnaire**, check the academic year at the top. If it still shows last year, check the school time zone and your term dates. Wait for the new year to appear before importing the new list. [Import the registration list](MEMBER_COLLABORATION_GUIDE.md#team-list) while collection is closed. Check the names, classes and school emails, then open the questionnaire and share its link. Each prefect confirms their own details and availability.

## Head access

On an active site, the verified Head manages the team and accounts with the same school sign-in. This access ends when the Head's term ends. If two terms overlap, review the dates before confirming shared access. Each Head signs in separately. The school designates who can maintain the host and restore backups.

Keep the existing site available until the changeover is approved. Confirm the old site's access arrangements separately. A blank installation starts its own records and duty counts. Recovery copies of the previous site remain under the school's retention policy.
