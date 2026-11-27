# Design

## Context

See [proposal.md](./proposal.md) for the motivation and user-visible scope, and [home-cover-companion](./specs/home-cover-companion/spec.md) for the behavior contract. The current home cover selects pre-composed character/background artwork; the outfit feature already provides transparent character pose assets. The project uses Taro 4 with React and WeChat Mini Program as a target.

The approved visual reference is [prototype.png](./prototype.png). It places the character and its speech bubble above the artwork's top boundary; the Earth and book remain fully visible beneath them.

## Goals / Non-Goals

**Goals:**

- Keep the scenic background asset independent of character identity and expression.
- Keep the character's resting pose, idle movement, and tap response consistent across all backgrounds.
- Preserve the selected outfit and background state already managed by the shop and backpack.
- Keep the composition aligned with the approved prototype on supported mini-program device widths.

**Non-Goals:**

- Changing shop prices, ownership, coin balance, redemption, or backpack rules.
- Adding new character or background products as part of this change.
- Reworking the rest of the home page or learning flows.

## Decisions

### Render the cover as a scene with a separate character layer

Replace the outfit/background composite lookup with a selected background scene plus a separate selected-character layer. Keep the scene image as the positioning reference. Place the character wrapper in a reserved area directly above the scene, with the arms resting on the scene's top border; keep the character artwork and its speech bubble outside the scene image bounds. The wrapper must not cover the Earth, book, title bubble, or other scene details. Background and outfit selection remain independent inputs.

**Alternatives considered:** Continue generating one image for every outfit/background pair, which retains the combinatorial asset burden; or overlay the character within the scenic image bounds, which conflicts with the approved prototype and can obscure the illustration.

### Redraw backgrounds once, without character-specific content

Provide one reusable artwork for each existing background choice (default, morning, and garden). Remove the student and student bubble, retain the comic palette and scenery, reposition the Earth to make room for the upper character, and put “今天想弄懂什么？” in the Earth's bubble. Keep the scene dimensions/aspect ratio consistent so one cover layout can display all scenes.

### Use dedicated transparent top-edge character poses

Provide greeting and surprised transparent poses for each available character, drawn in the same leaning-on-the-edge pose and sized around a common anchor point. These are character-only assets with no background or speech bubble. Reuse the existing outfit identity and palette; create the two required expressions in the new pose rather than scaling or cropping the old full-body pose, which can distort the character or place it incorrectly. The character wrapper owns the dialogue content, which changes with the expression.

### Use native styling for a small repeating idle motion

Animate only the separate character wrapper with a restrained vertical/tilt loop using supported WXSS keyframes; keep scene art and dialogue stationary. Tapping the character alternates between greeting and surprised pose and matching dialogue. Honor reduced-motion preferences where available and keep tapping functional when motion is disabled. Do not introduce an animation dependency. Taro's official [Animation API documentation](https://docs.taro.zone/docs/apis/ui/animation/) was reviewed for the project's animation capabilities and WeChat Mini Program support.

**Alternatives considered:** JavaScript timer-driven movement, which adds lifecycle and cleanup complexity; applying animation to the full cover, which would move the artwork and text unnecessarily.

### Retire the composite cover mapping after asset migration

Replace the outfit/background-keyed cover lookup with independent background and outfit asset selection. Update the asset README to describe scene and transparent character assets, and remove obsolete composite cover assets once all supported background choices have their replacement scene art. No backend or persisted inventory schema changes are needed.

## Risks / Trade-offs

- [New top-edge pose art may vary in scale or anchor between characters] → Define a shared transparent canvas size and arm/top-edge anchor, then review all characters together at the same cover width.
- [Character/dialogue may collide with content on narrow screens] → Reserve vertical space above the scene, use responsive positioning with bounded dimensions, and review the approved layout at the narrowest supported viewport.
- [Removing composite files may break other references] → Search all references and switch the home cover to the independent asset mapping before deleting obsolete images.
- [Continuous motion may distract or affect accessibility] → Keep the amplitude subtle, restrict animation to the character, and provide a reduced-motion path.

## Migration Plan

1. Create and review the three character-free scene backgrounds and transparent top-edge greeting/surprised poses for each character.
2. Implement the separate scene and character rendering, including responsive positioning, idle motion, dialogue, and tap toggling.
3. Switch the cover selection to independent outfit/background data and update asset documentation.
4. Remove the obsolete outfit/background composite artwork after verifying there are no remaining references.
5. Rollback by restoring the prior composite cover lookup and its assets; no user data migration is required.

## Open Questions

None. The visual reference and interaction behavior are approved.
