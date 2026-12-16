# Service Weave

**Sing Yin Study Prefect Duty Roster System**

[繁體中文](README.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

Service Weave helps the Study Prefect Team plan duties around each member’s availability. Prefects can check their duties, arrange swaps, ask for cover and agree on return duties.

[Try Service Weave locally](#local-practice) while we prepare the school site.

## New Head setup

[Copy the English setup prompt](docs/HEAD_HANDOVER.md) to install the code on a new Windows x64 PC. The new site starts with no accounts, rosters or duty history. The school arranges sign-in and activation separately. Once your Head access is active, [import the team list and open the questionnaire](docs/MEMBER_COLLABORATION_GUIDE.md#team-list).

## From a draft to a duty

**Head Study Prefect** — Open or create a draft in **Rosters**. Check assignments, closures and pending return duties before publishing. [See the confirmation screen](nicegui_app/assets/help/guide-head-publish-en.png)

**Study Prefect** — Open **My duties** to see when and where to report. Select a duty to request a change. Reply to invitations in **My notifications**. [See a sample invitation](nicegui_app/assets/help/guide-member-inbox-en.png)

**Teacher adviser** — With viewing access, open **Published rosters** to check the current regular, CP and custom rosters.

## If you need a change

Contact the Head **before 12:00 noon on the Saturday before your duty week**. After that, arrange a swap by private message with an available Study Prefect and inform the Head.

Check the deadline on your online request. Once you submit it, you can send a WhatsApp reminder asking the other prefect to sign in and reply. Follow the current roster until the change takes effect.

## Sharing a roster

After publishing, the Head can select **Share roster**, edit the English message and copy it or share it with the image on WhatsApp. Images of saved drafts carry a draft label.

With email enabled, the Head can send each team member a sign-in link or send each assigned prefect their own duties. The preview shows who needs a separate reminder.

## Common questions

**If I make Wednesdays available again, what happens to the half hour I booked off?**

An approved restriction from 15:30 to 16:00 stays in place until you make that time available again. If a new restriction overlaps a pending change, submit a fresh request for consent. [See the example](tests/test_effective_availability.py).

**How are duties counted?**

Published assignments count towards each prefect's workload. If a prefect misses a duty, the Head can remove its count and weight while keeping the roster and the correction history. Reports show scheduled hours. Attendance is checked separately. Filter by service to preview and download the same PDF.

**My changes were saved but the backup is incomplete. What should I do?**

Check the saved version and follow the backup instructions on screen. There is no need to publish again.

## Local practice

On Windows x64 with Python 3.15, open a new PowerShell window in the project folder and run these commands.

```powershell
py -3.15 -I -m venv .venv
.\.venv\Scripts\python.exe -I -B scripts\install_windows.py
$env:SING_YIN_APP_MODE = 'practice'
$env:SING_YIN_HOST = '127.0.0.1'
$env:SING_YIN_PORT = '8090'
$env:SING_YIN_LOCAL_MAINTENANCE = '1'
$env:SING_YIN_DATABASE_PATH = 'data/practice/runtime/practice.sqlite3'
$env:SING_YIN_BACKUP_DIR = 'data/practice/backups'
$env:SING_YIN_LOG_DIR = 'data/practice/logs'
.\.venv\Scripts\python.exe -B -X utf8 -m nicegui_app.launcher
```

Open the [practice site](http://127.0.0.1:8090/). Press Ctrl+C to stop. This entry lets you practise scheduling with sample data. It saves changes in `data/practice/`. Switching roles requires a separately configured demo.

For a new school site, open PowerShell from the Start menu and use a fresh clone. The practice settings stay in the original window after Ctrl+C.

School sign-in and email notifications require separate setup.

## Code and documentation

- [Scheduling rules](docs/ROSTER_POLICY_MODES.md) cover Monday to Thursday supervisors and the Friday rotation. [`roster_policy`](packages/roster_policy/roster_policy/) defines the rules and [`roster_core`](packages/roster_core/roster_core/) calculates eligibility and workload.
- The [NiceGUI interface](nicegui_app/ui/) supports phones and desktops. [Services](nicegui_app/services/) handle saving, publishing, duty changes, notifications and exports.
- [Design system](Professional_Design_System.md) · [School terminology](docs/DOMAIN_LANGUAGE.md) · [Branches and versions](docs/BRANCH_STRATEGY.md)

`main` contains the public source and local practice files. Use fictional examples in issues and contributions. Keep student details, school rosters, credentials and backups private. [Report security issues privately](https://github.com/JackyLi10777/Study-Prefect-Duty-Roster-System/security/advisories/new) under the [security policy](SECURITY.md).

## Authors and licence

LI Chuangjie Jacky (李創杰) and Codex co-created Service Weave. The original code and documentation use the [MIT License](LICENSE). Retain the copyright and permission notices when redistributing the software. See [NOTICE.md](NOTICE.md) for the terms covering music, fonts, school identity materials and third-party software.
