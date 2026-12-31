# Releasing Elanero

For a detailed, click-by-click walkthrough of building the package and submitting it in
Partner Center, see [docs/microsoft-store-submission.md](docs/microsoft-store-submission.md).

Every release ships four ways from the same source tag:

- **Microsoft Store:** `Elanero-<version>-x64.msix`. Microsoft signs it and updates users.
- **Portable:** `Elanero.exe`.
- **Installer:** `pdfeditor-<version>-setup.exe`, made with Inno Setup. It installs the app as a
  folder, which starts faster than the one-file exe because nothing is unpacked on launch.
- **Claude Desktop bundle:** `Elanero-<version>-x64.mcpb`, the MCP server packed for Claude Desktop
  (`build_exe.py --mcpb`). It is attached to the GitHub release only; its sha256 is in the notes.

The portable exe and the installer are unsigned until we have a code-signing certificate
(PLAN.md Phase 17 and Phase 18 S10).

## Release checklist

Follow these in order for each release. A step that says *not yet automated* has no command
yet: do it by hand as described, and don't invent one. The detailed Store steps are below.

1. **Version.** Use one `X.Y.Z` everywhere. These must all print it:

   ```sh
   grep -n '^version = ' pyproject.toml
   grep -n '__version__ = ' src/pdfeditor/__init__.py
   grep -n '"version": "' web/app/package.json web/app/package-lock.json | head -3
   grep -n 'APP_VERSION =' web/app/src/version.ts
   ```

   The lockfile has the version at the top and under `packages[""]`; edit both. The tag is
   `vX.Y.Z`, and the `version` job in `release.yml` fails if it doesn't match `__version__`.
2. **What's new.** There is no CHANGELOG file. The changelog is the "What's new in this version"
   section of `packaging/store/listing-en.md`, updated in the same PR. Pass:
   `uv run python scripts/store_listing.py` exits 0. The "must differ from the last tag" check
   runs in `release.yml` once the tag exists.
3. **Desktop checks.** Pass: every command exits 0.

   ```sh
   uv run ruff check . && uv run ruff format --check .
   uv run lint-imports && uv run mypy
   QT_QPA_PLATFORM=offscreen uv run pytest
   ```

4. **Web checks.** In `web/app`, after `npm ci`. Pass: every command exits 0.

   ```sh
   npm run typecheck && npm run lint && npm run format:check && npm run test
   npm run build && npx playwright test
   ```

   `npm run build` writes `web/app/dist`. The first `npx playwright test` needs
   `npx playwright install chromium`.

   **Accessibility (W8.5).** The component axe checks, the contrast checks and the motion checks
   run in `npm run test` above. The keyboard walkthrough runs in the nightly `web-e2e` workflow,
   which is not part of this step. Before a release, also do these three checks:

   - **Axe on the browser screens, on demand.** Run `gh workflow run web-a11y.yml --ref main`,
     then `gh run watch`. Pass: the `web-a11y` job is green, with no serious or critical
     violation in any browser. It is not a required check, so a failure doesn't block the merge;
     fix it or record why it can wait, and note the run URL in the release PR.
   - **Nightly keyboard walkthrough.** Pass: the latest `web-e2e` run on `main` is green:
     `gh run list --workflow web-e2e.yml --branch main --limit 3`.
   - **Manual screen-reader pass.** Use NVDA with Firefox on Windows, and VoiceOver with Safari on
     a Mac or iPad, on the start page, a document, and one dialog. Pass for each item:
     - The skip link is the first Tab stop, and Enter moves the focus to the document.
     - F6 and Shift+F6 cycle the regions, and the focus never lands on BODY.
     - The ribbon is announced as tabs, and its toggle buttons announce whether they are on.
     - The rails and the document tabs have names. The canvas is announced as "Document", and
       each page as "Page N of M". A scanned page with no text gives only its page number; that
       is expected, so note it rather than fail.
     - A dialog takes the focus when it opens, Esc closes it, and the focus returns to its opener.
     - With Windows high contrast on, the document view, the selected ribbon tab and one dialog
       keep visible borders and focus outlines.
     - With Windows animations turned off, the toasts show no animation.
     - On a touch screen, the ribbon buttons and tabs are at least 44 px.

     Note the results in the release PR. A failure found here is a bug to fix or record, as in
     step 7.
5. **Desktop exe and self-test.** Run `uv run python scripts/build_exe.py --test`. Pass: it
   prints `built ... (N MB)` with N at most 150, and the self-test report ends with
   `RESULT: OK`. Note N in the release PR.
6. **Web package.** Run `python scripts/build_web_wheel.py` (stdlib only; the command web-pytest
   runs). Pass: it exits 0, writes `dist/web/pdfeditor-web.zip` and `dist/web/manifest.json`,
   and its size check passes.
7. **Web pytest (manual run).** Run `gh workflow run web-pytest.yml --ref main`, then watch it with
   `gh run watch`. Pass: the `web-pytest` job is green. It isn't a required check, so a failure
   doesn't block the merge; fix it or record why it can wait, and note the run URL in the release PR.
8. **CI on main.** The PR's CI is green, and the last nightly run on `main` is too:
   `gh run list --workflow ci.yml --branch main --limit 5` (the nightly is a `schedule` run).
8a. **Performance (W8.3).**
    1. *Nightly perf is green.* `gh run list --workflow web-perf.yml --branch main --limit 3`: the latest
       `schedule` run is green. Open the latest "Perf trend" runs for `CI` and `Web perf`
       (`gh run list --workflow perf-trend.yml --limit 4`), and paste both tables into the release PR. Every
       `drift` row is fixed or explained in the PR.
    2. *The 4 s gate on the reference machine (decision 10, `docs/web/plan.md` line 95).* It is not automated.
       On the reference machine `<reference machine: CPU, RAM, OS, browser version>`: in `web/app`, `npm ci`,
       stage the engine assets as AGENTS.md says, `npx vite build --base=/ --outDir dist/perf`,
       `npx vite preview --outDir dist/perf --port 4176`, then
       `E2E_APP_URL=http://localhost:4176 PERF_RUNS=5 PERF_OUT=perf-release.json npx playwright test -c playwright.perf.config.ts`.
       Pass: the W2 `median` in `perf-release.json` is at most 4000 ms. Note the value, the machine and the
       browser version in the release PR. A failure blocks the release, unless the owner records why it can wait.

9. **Tag.** From the merged release commit on `main`:
   `git tag -a vX.Y.Z -m "Elanero X.Y.Z" && git push origin vX.Y.Z`. Pass: `release.yml` starts
   and its `version` job is green.
10. **Build, test and GitHub release (automated).** `release.yml` runs `ci` (the full test run and
    the only app build), then `github-release`, which attaches `Elanero.exe`,
    `pdfeditor-X.Y.Z-setup.exe` and the Claude Desktop bundle `Elanero-X.Y.Z-x64.mcpb`. Its notes
    list the MCP tools and the bundle's sha256 (`scripts/release_notes.py`). Pass: release
    `vX.Y.Z` exists with all three files, and its notes name the bundle. Re-run only a failed job.
10a. **Move the perf baseline (after a green release).** Open a PR that sets `baseline_ref` in
    `tests/perf/budgets.json` to `vX.Y.Z`. Its body links the release's web-perf run (CODEOWNERS requires the
    link). The baseline moves only after the release, because the release's own web-perf run compares with the
    previous release.

11. **Store (approval).** `microsoft-store` waits in the `microsoft-store` environment. Read the
    What's New text, then approve it in Actions. Pass: the job uploads and submits the MSIX.
    The local MSIX and App Certification Kit checks are steps 5 and 6 under "Making a release".
12. **Web deploy (automated).** `.github/workflows/web-deploy.yml` builds the guide, the landing
    page and the web app into one site under `/app/` and deploys it to GitHub Pages. It runs on a
    push to `main` that changes its paths (`web/**`, `src/pdfeditor/**`, the web build scripts,
    `pyproject.toml`), on `workflow_dispatch`, and when `docs.yml` calls it for a docs change. The
    deploy job runs only for `main`. To run it by hand:

    ```sh
    gh workflow run web-deploy.yml --ref main
    gh run watch
    ```

    Pass: the `web-deploy` job is green.
13. **Cache busting (automated by the build).** No command to run. `web/app/vite.config.ts` (the
    `elanero-pwa` plugin) hashes every file in `web/app/dist` after the build and writes the result
    into `dist/sw.js`, the service worker made from `web/app/public/sw.js`. Its cache name is
    `elanero-<APP_VERSION>-<12 hex digits>`, where the digits are the start of the SHA-256 of the
    file list, so any changed file gives a new cache. The worker deletes the other `elanero-`
    caches when it activates. To see the name of a local build, after `npm run build` in
    `web/app`: `grep -o '"cacheName":"[^"]*"' dist/sw.js`.
14. **Post-release check.** Pass for each:
    - Download: `gh release download vX.Y.Z --pattern Elanero.exe --dir $env:TEMP\elanero-check`
    - Self-test: `& $env:TEMP\elanero-check\Elanero.exe --self-test --self-test-report $env:TEMP\st.txt`,
      then read the report: it must end with `RESULT: OK`.
    - Bundle: `gh release download vX.Y.Z --pattern "Elanero-*-x64.mcpb" --dir $env:TEMP\elanero-check`,
      then `Get-FileHash` on it (SHA256). The hash must equal the `sha256` in the release notes.
    - Web app: `curl -s -o /dev/null -w "%{http_code}\n" https://linguagraph.github.io/elanero-pdf-editor/app/`
      prints `200`. The landing page and guide are at https://linguagraph.github.io/elanero-pdf-editor/.
15. **Rollback (manual).** Nothing is automated. The web app and the desktop release each have
    their own procedure in [Rollback (manual)](#rollback-manual) below. Never force-push, and never
    move or delete a pushed tag: tags are the public source for the AGPL.

## Screen-reader pass (W8.5)

Owner checklist. NVDA and VoiceOver cannot be driven from CI, so this is done by hand on a build
that includes the W8.5 slices, before the W8.5 tick in PLAN.md. Record the results in the release
PR: tester, date, browser and screen-reader versions, pass or fail per line, and a bug link for
each failure.

- Accessibility run: `web-a11y green run: <URL>` (the owner fills in the URL of the first
  dispatched `web-a11y` run on `main`: `gh workflow run web-a11y.yml --ref main`, then
  `gh run watch`).

### NVDA with Firefox (Windows)

- [ ] Tab strip: move to a document tab and press Delete. NVDA announces the close, and focus
  goes to another open tab.
- [ ] Open a document. NVDA reads its name and the "Document" canvas, and the first page is
  announced as "Page 1 of M".
- [ ] Open the comments panel. The list reads each comment's name.
- [ ] Open the Stamp menu. Each item is read by its name.

### VoiceOver with Safari (Mac or iPad)

- [ ] Tab strip: move to a document tab and press Delete. VoiceOver announces the close, and
  focus goes to another open tab.
- [ ] Open a document. VoiceOver reads its name and the "Document" canvas, and the first page is
  announced as "Page 1 of M".
- [ ] Open the comments panel. The list reads each comment's name.
- [ ] Open the Stamp menu. Each item is read by its name.
- [ ] Touch target (iPad): on the touch screen, the ribbon buttons, the ribbon tabs and the Stamp
  menu items are at least 44 by 44 px. A control that is hard to hit reliably is a failure.

## One-time setup

- **Windows SDK:** provides `makeappx`, `makepri`, `signtool` and the App Certification Kit
  (`appcert`), used only at build time.
- **Visual Studio Build Tools** with the "Desktop development with C++" workload, then, in the
  repository's environment:

  ```sh
  uv run python scripts/build_bootloader.py
  ```

  This compiles PyInstaller's launcher locally (issue #90). The prebuilt one in PyInstaller's
  wheel matches malware packed with PyInstaller, and the Store's security scan rejected a
  package built with it. MSIX builds stop if the local launcher is missing; run the script
  again after reinstalling or upgrading PyInstaller (`--check` reports which launcher is in
  use).
- **Store identity:** copy `packaging/msix/identity.example.json` to
  `packaging/msix/identity.json` and fill in the values from Partner Center ▸ Elanero ▸
  Product management ▸ Product identity:

  | Partner Center | `identity.json` |
  |---|---|
  | Package/Identity/Name | `name` |
  | Package/Identity/Publisher (`CN=…`) | `publisher` |
  | Package/Properties/PublisherDisplayName | `publisher_display_name` |

  Then set `"reserved": true`. `identity.json` is git-ignored and must not be pushed. Without
  it the build uses the example's test identity, which the Store rejects.

## Making a release

Pushing the tag (step 3) starts `.github/workflows/release.yml`:

- **Tests and build:** runs the whole of CI: every test on Windows and Linux, the performance
  budgets and the install tests. CI doesn't run after a merge, so this is what proves the commit.
  It also makes the release's only build of the app, and every package comes from that build.
  The web perf job restores the PyMuPDF wheel from a cache keyed on `web-pytest.yml` and
  `web/spike/versions.json`. If either changed since the last web-pytest run, run
  `gh workflow run web-pytest.yml --ref main` first, or the release is blocked on a cache miss.
- **GitHub release:** attaches that `Elanero.exe`, installer and `.mcpb` bundle to a release for the
  tag (step 8). The notes list the MCP tools and the bundle's sha256.
  If this or the Store job fails, re-run just the failed job: nothing is built or tested again.
- **Microsoft Store:** waits for your approval in Actions (the `microsoft-store` environment),
  then packs that build as an MSIX with the Partner Center identity, uploads it, sends the listing
  from `packaging/store/listing-en.md` and submits it for certification. No visit to Partner
  Center is needed. Your approval is the last human check, so look at the What's New text before
  approving. This only works for updates: the API can't create the first submission, and it fails
  while another submission is in certification.

**Listing:** a release checks the listing before building anything. It stops if a section is
missing, a Store limit is exceeded, or **What's new in this version** is the same as in the last
tag. Update that section in the same PR that raises the version. For a release with no user-facing
changes, put `[same-whats-new]` in the tag's message. Images, pricing, age ratings and other
Partner Center settings aren't sent, and stay as they are.

**To stop at the draft,** for example to check a changed listing, set the repository variable
`STORE_SUBMIT` to `false`. The job then stops before committing. A draft made this way still shows
the previous package, because only the commit makes the Store process the new one, so submitting
it from Partner Center could ship the old package. Delete it there and release again with the
variable removed, or follow the manual steps below.

Its secrets live only in that environment: `MSIX_IDENTITY_JSON` (the content of
`identity.json`) and the Partner Center API credentials `MSSTORE_TENANT_ID`,
`MSSTORE_CLIENT_ID`, `MSSTORE_CLIENT_SECRET`, `MSSTORE_SELLER_ID` and `MSSTORE_PRODUCT_ID`
(issue #88). Renew the client secret in Entra ID before it expires and update
`MSSTORE_CLIENT_SECRET`. The manual steps below still apply when the workflow can't be used.

1. **Version.** Set every version as the Release checklist's step 1 lists. The Store version is
   `X.Y.Z.0`, and each upload must be higher than the last.
2. **Checks.** The PR's CI is green. The last nightly run on `main` should be too: it runs what
   pull requests skip, and it tests the merged code together.
3. **Tag.** Tag the release commit and push the tag, so every shipped build has public source
   (AGPL):

   ```sh
   git tag -a vX.Y.Z -m "Elanero X.Y.Z" && git push origin vX.Y.Z
   ```

4. **Build** from the tagged commit:

   ```sh
   uv run python scripts/build_exe.py --all --clean-env            # dist/Elanero.exe, dist/Elanero/
   uv run python scripts/build_exe.py --skip-build --msix          # dist/Elanero-X.Y.Z-x64.msix
   ```

   The MSIX step checks that every file made it into the package (makeappx sometimes skips
   freshly written files, so it retries), and fails rather than produce a short package.
5. **Test the package locally.** With Developer Mode on, unpack and register it, run the
   self-test through its alias, then remove it:

   ```powershell
   makeappx unpack /p dist\Elanero-X.Y.Z-x64.msix /d build\msix\installed /o
   Add-AppxPackage -Register build\msix\installed\AppxManifest.xml
   elanero --self-test --self-test-report $env:TEMP\st.txt; Get-Content $env:TEMP\st.txt
   Get-AppxPackage *Elanero-PDFEditor* | Remove-AppxPackage
   ```

   The report must say `channel: Microsoft Store` and end with `RESULT: OK`.
6. **Windows App Certification Kit.** In an **administrator** PowerShell (the kit needs
   elevation):

   ```powershell
   $kit = "C:\Program Files (x86)\Windows Kits\10\App Certification Kit\appcert.exe"; & $kit reset; & $kit test -appxpackagepath "$PWD\dist\Elanero-X.Y.Z-x64.msix" -reportoutputpath "$PWD\build\msix\wack.xml"
   ```

   Fix any failed test before uploading. Two results are expected and don't block
   submission: the optional "Blocked executables" test fails on text such as `cmd` and `reg`
   inside the Python, Qt and MuPDF libraries, and "High-DPI support" warns because Qt sets
   PerMonitorV2 at run time rather than in the exe's manifest.
7. **Upload.** Only for the first submission, or if the workflow can't be used. In Partner
   Center ▸ Elanero, start a submission:
   - **Packages:** upload the unsigned `.msix` from step 4 (build without `--sign-test`).
   - **Store listings:** paste from `packaging/store/listing-en.md` (its wrapped lines are one
     line each on the Store), and add the screenshots and images.
   - **Pricing:** free.
   - **Properties:** category Productivity; privacy URL from the listing file.
   - **Age ratings:** the IARC questionnaire; there's no user-generated content shared online.
   - **Submission options:** paste the certification notes from the listing file.

   The first submission goes to a private audience first; make it public once certified.
8. **GitHub release.** Attach `Elanero.exe`, the installer and the `.msix` to the release for
   the tag.

## Rollback (manual)

No workflow redeploys an older commit or retracts a release, and no command here does it for
you. Each step says what the repository provides and what is done by hand. The rule for both
parts is the same: revert on `main` and ship the revert, never rewrite history.

### Web app (GitHub Pages)

`web-deploy.yml` deploys the tip of `main` only. Its `workflow_dispatch` takes no commit, so it
can't redeploy an older one. The deploy runs on a push to `main` that changes its paths, on a
manual run, and when `docs.yml` calls it. A tag does not deploy the web app. Pages replaces the
whole site on each deploy, so a rollback brings back the guide and landing page too.

1. **Find the last good deploy.** Each successful run's `headSha` is the commit it deployed. A
   deploy started by `docs.yml` may be listed under either workflow, so check both:

   ```sh
   gh run list --workflow web-deploy.yml --branch main --status success --limit 5 --json headSha,createdAt,url
   gh run list --workflow docs.yml --branch main --status success --limit 5 --json headSha,createdAt,url
   ```

   If neither list shows the deploy you expect, open the run in Actions and read its commit there.
2. **List the commits to undo.** Use the paths the two workflows filter on, so the list matches
   what triggered a deploy:

   ```sh
   git log --oneline <headSha>..main -- web src/pdfeditor scripts/build_web_wheel.py scripts/web_package.py scripts/stage_engine_assets.mjs scripts/build_site.py pyproject.toml docs/guide docs/landing mkdocs.yml .github/workflows/web-deploy.yml .github/workflows/docs.yml
   ```

   Drop the paths you don't need to revert, for example `docs/guide` for a web-only fault.
3. **Revert in a PR.** Start a branch from the current `main` and revert each commit from step 2,
   newest first. PRs are squash-merged, so each commit is one PR's squash commit:

   ```sh
   git fetch origin main
   git switch -c revert-web-<name> origin/main
   git revert <sha>
   git push -u origin revert-web-<name>
   gh pr create --base main --head revert-web-<name>
   ```

   Merge it like any other PR, once its checks are green.
4. **Deploy the revert.** If the revert touches a path from step 2, the merge to `main` starts
   `web-deploy.yml` (or `docs.yml`) by itself. Watch it with `gh run list --workflow web-deploy.yml --branch main --limit 3`
   and `gh run watch`, and pick the run. If no path in the revert matches, start it by hand:

   ```sh
   gh workflow run web-deploy.yml --ref main
   gh run watch
   ```

   Pass: the `web-deploy` job is green.
5. **Check the site.** The app returns `200`:
   `curl -s -o /dev/null -w "%{http_code}\n" https://linguagraph.github.io/elanero-pdf-editor/app/`.
   Its service worker names the build (step 13), so the name changes with the deploy:
   `curl -s https://linguagraph.github.io/elanero-pdf-editor/app/sw.js | grep -o '"cacheName":"[^"]*"'`.

**What the user sees.** After the deploy, a page load gets the reverted app. The service worker
(`web/app/public/sw.js`) takes over on activation and deletes the older `elanero-` caches. A tab
that was already open keeps the code it loaded until it is reloaded.

Not used: re-running an old deploy run (`gh run rerun`). The repository doesn't document it, and
it would rebuild the old commit with today's tools, so it is not a supported rollback here.

### Desktop release (exe, installer, Store)

A release is a tag `vX.Y.Z`. The GitHub release holds `Elanero.exe` and the installer; the Store
gets the MSIX. The portable and installer builds make no network call, so their users learn of a
new release only from the release page. Store builds check the Store for updates.

1. **Point people at a good version (manual).** Nothing in the repository does this:
   - Mark the last good release as the latest one, so the repository's latest-release link
     points to it. No workflow does this; by hand: `gh release edit vGOOD --latest` (the flag is
     checked against `gh release edit --help`).
   - Remove a bad release's files, if its files must not be downloaded:
     `gh release delete vBAD --yes`. Never add `--cleanup-tag`: the tag and its source stay.
   - The Store cannot be rolled back from the repository. The `microsoft-store` job only creates a
     new draft submission, and it fails while another is in certification. Withdrawing or replacing
     a submission is done in Partner Center, for Elanero. That procedure is not in the repository,
     so read Partner Center's own options before you act.
2. **Ship the fix as a new version.** The Store needs a higher version, and a tag is never reused:
   - Revert the bad commits on `main` as in the web part, step 3, or land a fix. Then bump every
     version as in the checklist's step 1, and update "What's new" in
     `packaging/store/listing-en.md`. `release.yml` refuses a What's new that is the same as the
     last tag.
   - Run the checklist from step 2 onward for the new version, and push the new tag as in step 9.
     Re-running the old tag does not fix anything: the build would be the same bad one.
3. **Users.** A release's files stay downloadable from its page until a deletion. The Store
   update reaches Store users once the new package is certified.

## Licensing (AGPL)

- Every build we distribute must correspond to a public tag; don't upload a build made from
  uncommitted changes.
- The package contains `LICENSE` and the third-party notices (Help ▸ About shows both, with
  the source link).
- The Store description links to the source.
