# Contributing / 參與開發

Work from a fresh branch based on the [review branch](docs/BRANCH_STRATEGY.md).
Preserve the existing product mark. Explain the task, the user-visible change
and what you verified. Keep deployments, personal data, access settings and
device logs out of commits. Report vulnerabilities [privately](SECURITY.md).

從公開檢閱分支另開工作分支，說明使用者要完成的操作、改動和已核對的結果。
如改動共用介面，請同步更新[設計規範](Professional_Design_System.md)，
以合成資料核對手機和桌面實際畫面。提交前檢查差異及檔案清單。

## Core checks / 排更核心檢查

From the repository root with Python 3.15 and Git, create a virtual environment,
then run these commands in that environment. Only pytest and its dependencies
are needed for these tests.

```sh
python -m pip install --require-hashes --only-binary=:all: -r requirements-tests.txt
python -B -m pytest -p no:cacheprovider
python -B scripts/check_repository_hygiene.py
git diff --check
```

This selection includes the policy, codec, assignment modes, dated availability and Git hygiene
tests. The source review excludes the private release toolchain, operational
records and host-specific checks. The curated branch has no automated deploy
step. See [README](README.md) to run the optional local practice app.
