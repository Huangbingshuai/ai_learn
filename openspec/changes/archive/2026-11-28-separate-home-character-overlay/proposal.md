# Proposal

## Why

Homepage covers currently combine the scenery, Earth, a student, and speech bubbles into per-outfit/per-background images. This makes each new character or background require more composite artwork and prevents the selected learning companion from being positioned and interacted with independently.

## What Changes

- Redesign every existing homepage background (default, morning, and garden) as a reusable scene: remove the student and the student's speech bubble, reposition the Earth, and have the Earth ask “今天想弄懂什么？” in its own dialogue bubble.
- Render the user's selected learning character as a separate transparent character layer above the cover's top edge, leaning over it with its arms resting on the edge. Keep the character and its dialogue bubble outside the background artwork so the scene remains unobstructed.
- Give the character a subtle idle motion. Tapping it switches between greeting and surprised expressions and updates its separate dialogue bubble.
- Use one background scene with one selected character at runtime, removing the need to maintain pre-composed images for every outfit/background combination.

## Capabilities

### New Capabilities

- `home-cover-companion`: Defines how reusable Earth-and-book backgrounds, the selected learning character, dialogue, and character interaction compose on the home page.

### Modified Capabilities

None.

## Impact

- Affects the home cover renderer and its styling in `frontend/src/features/home.tsx` and `frontend/src/pages/index/index.css`.
- Reworks background selection/rendering currently mapped in `frontend/src/features/home-cover.ts` and `frontend/src/features/home-cover-key.ts`, and reuses transparent character pose sheets from `frontend/src/features/outfits.tsx`.
- Replaces existing composite cover art with separate reusable background artwork and updates the asset inventory documentation.
- No backend, API, coin balance, redemption, or backpack behavior changes are required.
- Approved UI prototype: [prototype.png](./prototype.png).
