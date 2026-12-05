# Proposal

## Why

The mini program is currently reviewed in WeChat Developer Tools, which makes it difficult to share a browser-based design preview. The existing `prototype/index.html` covers only an earlier subset of screens, while the current Taro frontend contains the complete UI that stakeholders need to review.

## What Changes

- Add a browser-renderable H5 preview that reuses the current React/Taro screens, styles, and illustration assets so the preview follows the production UI.
- Cover all seven primary tabs and their related screens, including learning, question bank, knowledge library, answering and feedback, mistakes, favorites, profile, records, shop, backpack, and coin ledger.
- Recreate the phone status area, WeChat capsule, and home indicator visible in the reference screenshots within the browser preview.
- Provide deterministic local mock data, using the values visible in the supplied screenshots for the sample account. Preview interactions must not call production account or learning services.
- Add H5 preview and build commands with an output location separate from the WeChat mini-program build, plus concise run instructions.

## Capabilities

### New Capabilities
- `browser-prototype`: View the current mini-program UI in a browser using local sample data and navigate its main and related screens.

### Modified Capabilities
- None. Existing learning, account, knowledge-library, and shop behavior remains unchanged.

## Impact

- Frontend build configuration and scripts; browser-only preview data/API selection; preview run documentation.
- Reuses the existing Taro React screen components, design tokens, and image assets. No backend API or database changes are expected.
- The WeChat build must retain its current target, output, and runtime behavior.
