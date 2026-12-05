# Tasks

## 1. Add an isolated H5 build target

- [x] 1.1 Add Taro H5 platform support aligned with the existing Taro 4.3.3 packages and add preview/build scripts; verify the H5 command starts and emits files under a dedicated directory separate from `frontend/dist`.
- [x] 1.2 Configure the H5 target to select preview-only behavior while retaining the current WeChat target and output; verify the existing `build:weapp` command still builds to `frontend/dist` with the same required environment.

## 2. Provide deterministic preview data

- [x] 2.1 Add a local fixture provider matching the current API response shapes and seed it with the screenshot account, including the visible profile statistics, coin balance, question-bank entries, and recent records; verify linked screens display consistent values without backend availability.
- [x] 2.2 Route H5 preview requests to the fixture provider and isolate any browser storage namespace; verify preview interactions issue no production API, login, upload, or commerce requests while the WeChat target retains its service client.

## 3. Render and navigate the complete UI

- [x] 3.1 Add a responsive phone presentation shell with the screenshot status area, WeChat capsule, and home indicator; verify it fills a narrow browser viewport and remains centered at the app's 375-pixel design width on desktop.
- [x] 3.2 Exercise all seven primary tabs and connected screens, including generation, question bank, knowledge library, answering/feedback, evidence and question-number sheets, history/results, mistakes, favorites, profile, shop, backpack, and coin ledger; verify each route and its return/navigation actions render locally.
- [x] 3.3 Wire visible review controls to local state for representative answer, filter, detail, and shop interactions; verify the UI responds without changing real account or learning data.

## 4. Document and review the browser preview

- [x] 4.1 Add the H5 commands, browser URL, output directory, and mock-data limitations to `docs/运行与验收.md`; verify the documented commands match the frontend scripts.
- [x] 4.2 Build both targets and review the five supplied reference screens in the browser at the matching phone viewport; verify the H5 build uses its dedicated output, the WeChat build remains intact, and screenshot-account values match the references.
