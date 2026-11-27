# Home Cover Companion Specification

## Purpose

Defines a reusable home cover where the Earth-and-book scene stays independent from the user's selected learning character, while the character remains visible and interactive above the scene.

## Requirements

### Requirement: Home cover backgrounds are reusable scenes without a student character
Each available home cover background MUST show the Earth-and-book scenery and the Earth asking “今天想弄懂什么？”, without including a learning character or that character's dialogue bubble.

#### Scenario: User views any available background
- **WHEN** a home cover background is displayed
- **THEN** the Earth-and-book scene and the Earth's question are visible, with no student character or student dialogue embedded in the background

### Requirement: Selected learning character rests above the cover scene
The home cover MUST display the user's currently selected learning character as a separate figure positioned above the background image's top edge, with the character appearing to lean on that edge without obscuring the background illustration.

#### Scenario: User views the home cover
- **WHEN** the home cover is displayed with a selected learning character
- **THEN** that character appears above and resting on the background image's top edge, while the Earth-and-book artwork remains unobstructed

#### Scenario: User changes the selected character or background
- **WHEN** the selected learning character or background changes
- **THEN** the cover shows the newly selected character in the same top-edge position over the selected background

### Requirement: Learning character has independent dialogue and idle motion
The selected learning character MUST show its own dialogue outside the background artwork and MUST have subtle idle motion that does not obscure the cover scene.

#### Scenario: Home cover is idle
- **WHEN** the home cover remains visible without user interaction
- **THEN** the selected character performs a subtle repeating motion and its separate dialogue remains readable

### Requirement: Tapping the learning character changes its expression
The selected learning character MUST respond to a tap by switching between greeting and surprised expressions, and its separate dialogue MUST update to match the shown expression.

#### Scenario: User taps the character while greeting
- **WHEN** the character is showing its greeting expression and the user taps it
- **THEN** the character changes to its surprised expression and its dialogue updates to the surprised state

#### Scenario: User taps the character while surprised
- **WHEN** the character is showing its surprised expression and the user taps it
- **THEN** the character changes to its greeting expression and its dialogue updates to the greeting state
