# Tasks

## 1. Reusable Cover and Character Artwork

- [x] 1.1 Redraw the default, morning, and garden cover scenes without students or student dialogue; keep Earth and book unobstructed, reposition Earth, and add the Earth's “今天想弄懂什么？” bubble. Verify all three delivered scenes share a consistent aspect ratio and pass a side-by-side review against the approved prototype.
- [x] 1.2 Create transparent top-edge greeting and surprised poses for each available character, with a shared canvas size and arm-rest anchor. Verify every pose aligns to the same cover edge and the greeting/surprised states are distinguishable at home-cover display size.
- [x] 1.3 Update `frontend/src/assets/coin-shop/README.md` with the scene and character asset inventory, dimensions, and pose naming; verify every delivered asset is documented and every documented path exists.

## 2. Independent Home Cover Rendering

- [x] 2.1 Replace the outfit/background composite lookup with independent selected-background and selected-character rendering in `frontend/src/features/home.tsx`, `frontend/src/features/home-cover.ts`, and `frontend/src/features/home-cover-key.ts`. Verify every supported outfit/background selection renders the matching pair without a composite asset dependency.
- [x] 2.2 Add the top-edge character layout, separate character dialogue, subtle idle animation, and tap-to-toggle greeting/surprised states in `frontend/src/pages/index/index.css` and the home cover renderer. Verify tapping alternates both pose and dialogue, and the background scene remains stationary and unobstructed.
- [x] 2.3 Add or update focused tests for independent asset selection and character interaction state; verify tests cover default state, tap toggling, dialogue changes, and outfit/background changes.

## 3. Migration and Visual Integration

- [x] 3.1 Remove obsolete outfit/background composite artwork and update any remaining asset references. Verify repository search finds no runtime references to retired composite cover assets and the asset inventory matches the retained files.
- [x] 3.2 Verify the complete home cover at the narrowest supported viewport and a standard viewport, including idle and both tap states; confirm character placement matches the approved prototype and does not cover scene details.
- [x] 3.3 Run the frontend's relevant build and checks; verify there are no type, compile, or asset-resolution errors in the home cover changes.
