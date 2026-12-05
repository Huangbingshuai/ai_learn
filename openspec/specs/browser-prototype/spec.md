# browser-prototype Specification

## Purpose

Provides a browser-based review mode for the existing WeChat mini-program UI, allowing stakeholders to inspect its screens and common interactions with local sample state.

## Requirements

### Requirement: Render every primary and related screen

The browser preview SHALL render all seven primary tabs and the connected screens, dialogs, and sheets implemented by the current mini-program.

#### Scenario: Visit each primary tab
- **WHEN** a reviewer selects any primary tab in the preview
- **THEN** the corresponding mini-program screen is displayed with its current navigation state

#### Scenario: Open a related screen
- **WHEN** a reviewer opens a screen linked from a primary tab, such as a question, result, record, shop, backpack, or coin ledger
- **THEN** the preview displays that screen and provides the same available return or navigation actions as the mini-program

### Requirement: Preserve the current UI and reference appearance

The browser preview SHALL use the current mini-program layouts, text, styles, and illustration assets, and SHALL simulate the device and WeChat chrome shown in the supplied screenshots.

#### Scenario: Compare a supplied reference screen
- **WHEN** a reviewer opens a screen represented by a supplied screenshot at the matching phone viewport
- **THEN** its visible layout, colors, copy, artwork, status area, WeChat capsule, bottom tabs, and home indicator match the mini-program reference

#### Scenario: Review an unpictured screen
- **WHEN** a reviewer opens a screen without a supplied screenshot
- **THEN** its appearance follows the current mini-program implementation and bundled assets

### Requirement: Use stable local sample data

The preview SHALL use deterministic local fixtures, including the account values and visible content supplied in the screenshots, and SHALL show coherent sample content on screens without screenshot data.

#### Scenario: Load the sample account
- **WHEN** a reviewer opens the preview
- **THEN** the home, profile, question bank, practice, and shop screens show the corresponding fixed sample account data without requiring sign-in

#### Scenario: Revisit a related screen
- **WHEN** a reviewer navigates between screens that show the same account, topic, or practice record
- **THEN** those screens show mutually consistent fixture values

### Requirement: Keep preview interactions local

Preview controls SHALL provide visible local responses for the represented navigation and review interactions without invoking production account, learning, or commerce services.

#### Scenario: Use a preview control
- **WHEN** a reviewer changes a tab, opens a detail or sheet, selects a sample answer, or confirms a sample shop action
- **THEN** the preview updates its local UI state and sends no request that changes production data

#### Scenario: Load the preview without backend access
- **WHEN** the preview is opened while the backend is unavailable
- **THEN** its sample screens remain viewable and navigable using local fixtures

### Requirement: Provide a separate browser preview target

The project SHALL provide a documented way to start and build the H5 preview for browser review without requiring WeChat Developer Tools.

#### Scenario: Start browser review
- **WHEN** a developer runs the documented preview command
- **THEN** a browser can load the complete preview using the local sample account

#### Scenario: Build browser preview assets
- **WHEN** a developer runs the documented H5 build command
- **THEN** browser preview assets are emitted to a dedicated output location

### Requirement: Isolate the WeChat mini-program target

Adding or building the browser preview SHALL preserve the existing WeChat build target, its output location, and its runtime behavior.

#### Scenario: Build the WeChat mini-program
- **WHEN** a developer uses the existing WeChat build command
- **THEN** the mini-program is produced for the same target and output location without enabling preview fixtures or browser-only behavior
