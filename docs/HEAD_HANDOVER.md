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

1. Ask the school to confirm the trusted sign-in route, who will look after backups and when your term begins. Confirm the school time zone too. If no time zone is set, terms change at midnight UTC (08:00 in Hong Kong).
2. At first setup, the authorised operator selects Head and chooses the current or next school year in the directory. After saving, choose **Set up school email** and check your name, class and term before confirming the address. The operator also matches the site's initial Head authorisation to your verified school sign-in. The address and team list alone cannot grant access.
3. Open `/members` with your own school account. Check your name, class and Head term before confirming activation. If the appointment is missing or incorrect, stop and ask the operator to check your school sign-in and appointment. The questionnaire link is for prefect registration. When your term starts, check that you can open the Head workbench and account management. Signing in again will not promote an existing member account.

## Set up the team

In **Prefect list and questionnaire**, check the academic year at the top. If it still shows last year, check the school time zone and your term dates. Wait for the new year to appear before importing the new list. [Import the registration list](MEMBER_COLLABORATION_GUIDE.md#team-list) while collection is closed. Check the names, classes and school emails, then open the questionnaire and share its link. Each prefect confirms their own details and availability.

## Head access

On an active site, the verified Head manages the team and accounts with the same school sign-in. This access ends when the Head's term ends. If two terms overlap, review the dates before confirming shared access. Each Head signs in separately. The school designates who can maintain the host and restore backups.

Keep the existing site available until the changeover is approved. Confirm the old site's access arrangements separately. A blank installation starts its own records and duty counts. Recovery copies of the previous site remain under the school's retention policy.
