# Design

## Context

`frontend` is a React/Taro 4.3.3 WeChat mini-program compiled with webpack 5. Its single page entry renders the seven primary tabs and their related screens. `frontend/config/index.ts` currently configures the WeChat target and `frontend/package.json` has WeChat-only preview/build scripts. The existing static `prototype/index.html` implements an earlier, smaller screen set, so it cannot serve as a faithful view of the current app.

The mini-program already owns the layouts, design tokens, and art assets. The browser preview needs to add only the platform shell, a local data source, and an isolated H5 build path. The supplied screenshots provide appearance and sample-account references for a subset of screens; the current frontend source and assets are the reference for the remaining screens.

## Goals / Non-Goals

**Goals:**

- Render the current app screens in a browser by reusing the Taro React UI and its assets.
- Reproduce the phone status area, WeChat capsule, and home indicator shown in the screenshots.
- Use deterministic fixtures for the screenshot account and coherent sample records for the remaining screens.
- Let reviewers navigate the primary tabs and exercise the visible local UI without login or backend services.
- Keep the WeChat build target and output independent from the H5 preview.

**Non-Goals:**

- Connecting the preview to real accounts, the backend, or production storage.
- Performing real generation, file upload, answer submission, coin redemption, or account changes.
- Replacing the WeChat mini-program or redesigning its UI.

## Decisions

### Compile the existing Taro UI to H5

Add the Taro H5 platform support and preview/build scripts to the frontend. The H5 target will render the existing page and feature components, rather than rebuilding each screen in duplicate HTML/CSS. This gives unpictured routes the source-defined appearance and avoids two independent implementations drifting apart. The H5 build will use a target-specific configuration branch and a dedicated output directory such as `frontend/dist-h5`; the existing `frontend/dist` WeChat output remains reserved for `build:weapp`.

The current Taro packages are pinned at 4.3.3, so any H5 platform package will be aligned to that version instead of upgrading the framework as part of this change. Taro's current official documentation describes the H5 platform plugin, the `taro build --type h5` target, and H5-specific configuration: [H5 development](https://docs.taro.zone/docs/h5), [platform plugins](https://docs.taro.zone/docs/platform-plugin/), [compile configuration](https://docs.taro.zone/docs/config-detail/), and [Taro configuration](https://docs.taro.zone/docs/config).

### Add a browser-only device shell

Wrap the H5 content in a phone viewport using the app's 375-pixel design width. On wide screens, center the phone surface; on narrow screens, let it fill the browser viewport. Draw the status bar, WeChat mini-program capsule, and bottom home indicator as preview-only UI, since the browser does not supply the native chrome visible in the screenshots. Keep the mini-program's own tabs and page content in the shared Taro UI.

### Select a local fixture provider for preview builds

Add a fixture provider at the API-client boundary and select it only for H5 preview builds. The WeChat target continues to use the current authenticated service client. The fixture set will include the screenshot profile and visible sample values (including 23 rounds, 96 correct answers, 41% accuracy, 100 coins, the shown question-bank items, and recent learning records); related screens will refer to the same profile, topics, and records. Other routes will use stable examples shaped like the existing API types.

The preview provider will not call network, login, upload, or real commerce APIs. UI actions such as changing tabs, opening details, selecting an answer, switching a sample outfit, or confirming a sample purchase will update only local preview state. Any browser storage used by the preview will use a separate namespace, so it cannot reuse or overwrite the WeChat session keys.

### Keep preview behavior representative and bounded

Use the fixture provider to exercise the screens and common interaction states, including question selection and feedback, evidence and question-number sheets, history/record navigation, mistake and favorite practice, shop categories, item details, backpack selection, and coin-ledger filters. Backend-only outcomes remain fixed sample states; the preview does not need to reproduce service validation, asynchronous processing, authentication, or transactional guarantees.

### Document the preview workflow

Add a short section to the existing runbook with the H5 development command, browser URL, static build command, output directory, sample-data behavior, and the fact that backend connectivity is not required. Taro's official CLI documentation lists `taro build --type h5 --watch` and `taro build --type h5` for browser preview and build: [Taro installation and usage](https://docs.taro.zone/docs/GETTING-STARTED).

## Risks / Trade-offs

- **Some Taro APIs or components may behave differently on H5** → Keep the preview provider and any compatibility shims behind the H5 target, then validate all screen routes and overlays in a browser while preserving the existing WeChat build.
- **Simulated device chrome cannot reproduce native WeChat behavior exactly** → Match the visible screenshot shell and dimensions while keeping the shell separate from app controls; verify the five supplied reference screens at the intended phone viewport.
- **A full fixture provider can become stale as API types change** → Reuse existing API types and keep fixtures in one preview-only module; update them alongside UI changes.
- **H5 build output could overwrite the WeChat bundle if it shares `outputRoot`** → Set and verify a dedicated H5 output directory before exposing the build command.

## Migration Plan

No account data or backend migration is required. Add the H5 target, local fixture provider, device shell, scripts, and runbook instructions. To roll back, remove the H5-only scripts/configuration and preview adapter/shell; the WeChat command and its output remain the operational path throughout.
