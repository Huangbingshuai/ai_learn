# Question number navigation prototype

- Closest Stageshow references: `examples/phone-touch` for a focused mobile action and `examples/controls` for explicit selected states.
- Product styling: reused the mini program's cream paper, ink outline, warm yellow selection, mint correct state, and existing compact header/tab proportions.
- Story: open the question counter, scan the numbered grid and its correct/wrong states, select a question, then return to the updated question with the panel closed.
- Layout decision: a bottom sheet keeps the question readable and avoids inserting a large grid into the answer flow. The counter remains the visible entry point.
- The first version was a standalone review prototype. After user approval, the same interaction was implemented in the mini program's answer review route and connected to the saved answer receipts.
- The prototype interaction was checked in Chrome at a mobile viewport. The mini program code compiled in development mode. A real WeChat device/simulator pass and accessibility assistive-technology pass were not performed.
