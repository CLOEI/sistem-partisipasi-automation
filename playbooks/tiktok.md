# Tiktok playbook

Lessons learned by the agent. Keep bullets short and actionable.

## Selectors that work
## Traps
## Proof screenshots
- (2026-11-18) TikTok on Indonesian locale exposes the like control with aria-label 'Suka' (not 'Like'); click by that label rather than English text.
- (2026-11-18) A successful 'Suka' click is not proof of the like state — this run had no aria-pressed/screenshot verification, so capture the button's aria-pressed (or a screenshot) before moving on to follow.
- (2026-11-18) TikTok video deep-links can be gated by a login/signup overlay; pressing Escape was attempted but the run ended needs_human without proving the modal closed — always verify the overlay is gone (Like/Follow buttons clickable, no dialog role present) before interacting.
