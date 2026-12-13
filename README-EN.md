# Service Weave · 服事經緯

**Sing Yin Study Prefect Duty Roster System** · [繁體中文](README.md) · [Report a security issue](SECURITY.md) · [MIT](LICENSE)

The Head builds duty rosters from availability, reviews exceptions and publishes a schedule. Study prefects follow notifications to their duties, request swaps or cover, and arrange return duties. Teacher advisers review published arrangements. Access depends on the current role and permissions.

> **Local delivery in progress.** On 12 December 2026 the previous site displayed a maintenance page. The successor has no installed-site URL for users yet. This development status is not deployment or institutional activation approval.

## Common tasks

| Role | Start here | Check |
| --- | --- | --- |
| Head | Open or create a draft, review it, then publish | Dates, posts, availability, closed seats and pending return duties |
| Study prefect | Open the notification, then check the relevant duty | Date, time, location and approval status |
| Authorized teacher reader | View current published regular, CP and custom rosters | Dates, version and duties |
| Successor | Practise with synthetic records | Complete a roster, review it and handle a change independently |

Fairness counts published assignments and their weights. When the Head confirms that a duty was missed, a correction can remove its contribution without erasing the roster or correction history. The Head can choose weekday supervisors and the Friday rotation separately. See [Duty Supervisor rotation](docs/ROSTER_POLICY_MODES.md).

Heads can filter scheduled hours by service and preview the PDF before downloading it. These hours do not certify attendance. Teacher access covers current published rosters only.

An approved Wednesday restriction from 15:30 to 16:00 stays in effect when the member makes Wednesdays available again. Only an explicit release by the member lifts that restriction. If a new restriction overlaps a pending duty change, submit a fresh request for consent. [See the scheduling example](tests/test_effective_availability.py).

Students sign in with @syss.edu.hk and staff with @singyin.edu.hk. Existing school permissions still determine what each person can see and do.

The Head can share a saved roster image marked as a draft. After publication, email is optional. A configured service can send a sign-in link to each team member or an individual schedule to each assigned prefect. Members can share a WhatsApp reminder asking a classmate to sign in and respond to a duty change. The Head can see who needs a separate reminder before sending. Keep practice messages away from live recipients.

Choose **Share roster** on the publication receipt, the published roster or My duties. Review and edit the English message before copying it or sharing the image. Requests for the Head to arrange a change must reach the Head before 12:00 noon on the Saturday before the duty week. Agreed swaps may still be reported afterwards. Online requests have their own deadline.

If a save succeeds but the backup is incomplete, check the saved version and the backup status before taking further action. Repeating a publication may produce another version.

## Source guide

| Location | Responsibility |
| --- | --- |
| [`roster_policy`](packages/roster_policy/roster_policy/) | Configurable scheduling rules |
| [`roster_core`](packages/roster_core/roster_core/) | Eligibility, assignments and workload |
| [Services](nicegui_app/services/) | Drafts, publishing, changes, notifications and exports |
| [User interface](nicegui_app/ui/) | Shared NiceGUI workflows for phones and desktops |
| [Design system](Professional_Design_System.md) | Update the relevant guidance alongside each design change |
| [Contributing](CONTRIBUTING.md) | Public source scope, checks and branch rules |

## Public source

The protected `main` branch contains reviewed public source and documentation for inspection and local practice. Check installation and acceptance records to identify the running version. Merging into `main` does not activate the website.

Use synthetic examples. Keep student information, operational rosters, personal contacts, databases, browser sessions, backups and host settings out of public issues and commits. Use [private vulnerability reporting](https://github.com/JackyLi10777/Study-Prefect-Duty-Roster-System/security/advisories/new) for security issues.

## Local practice

Use Windows x64, Python 3.15 and a new PowerShell window. Run from a fresh checkout of this branch. For scheduling only, see the [core checks](CONTRIBUTING.md).

```powershell
py -3.15 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: --require-hashes -r requirements.lock
$env:SING_YIN_APP_MODE = 'practice'
$env:SING_YIN_HOST = '127.0.0.1'
$env:SING_YIN_PORT = '8090'
$env:SING_YIN_LOCAL_MAINTENANCE = '1'
$env:SING_YIN_DATABASE_PATH = 'data/practice/runtime/practice.sqlite3'
$env:SING_YIN_BACKUP_DIR = 'data/practice/backups'
$env:SING_YIN_LOG_DIR = 'data/practice/logs'
.\.venv\Scripts\python.exe -B -X utf8 -m nicegui_app.launcher
```

Open http://127.0.0.1:8090/ and use Ctrl+C to stop. Practice uses synthetic records
and keeps local changes under `data/practice/`. Demo sessions are temporary.

The review branch uses the upstream NiceGUI package, sample readings and the
product mark. It omits the private release toolchain, operator history, host
settings, crest files, profile images and audio recordings. Administration
features that depend on an installed host, an external service or equipment
are included for source inspection only.

## Authors and licence

LI Chuangjie Jacky (李創杰) and Codex co-created Service Weave. The original code and documentation are available under the [MIT License](LICENSE). Retain the copyright and permission notices when redistributing the software. See [NOTICE.md](NOTICE.md) for third-party software, music, fonts and school identity materials.
