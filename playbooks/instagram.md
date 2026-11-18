# Instagram playbook

Lessons learned by the agent. Keep bullets short and actionable.

## Selectors that work
## Traps
## Proof screenshots
- (2026-11-18) Instagram post URLs with rpxt/srtk tracking params load directly; preserving them works for like/follow tasks.
- (2026-11-18) Auto-generated element ids like 'e19' can click the like control but are not stable selectors; re-resolve the button each run and verify via screenshot/aria-label change (Like → Unlike) when available.
- (2026-11-18) On an Instagram post page, clicking the author's username link in the post header (e.g. 'cloudbank.id') navigates straight to that profile — no search needed to reach the account to follow.
- (2026-11-18) Capture the profile screenshot right after following (button state is the only follow-proof); re-navigating back to the post URL afterwards leaves no evidence of the follow state in the final post screenshot.
- (2026-11-18) Instagram post permalinks open fine with tracking query params appended (?vrfl=...&srtk=...); no need to strip them before navigating.
- (2026-11-18) On Instagram post pages the like control surfaced only as an opaque element handle ('e1') with no readable label/aria-pressed state, so confirm the like by screenshotting the post (filled heart / unlike affordance visible) instead of asserting an attribute.
- (2026-11-18) Instagram logged-out sessions block follow/like actions: direct reel URLs load, but profile URLs like instagram.com/<handle>/ hit a login/signup wall, so follow cannot be completed or verified unauthenticated.
- (2026-11-18) Clicking the reel/account link from a reel navigates within the reel viewer; use direct goto to instagram.com/<handle>/ to reach the profile, but expect an auth wall if not logged in.
- (2026-11-18) Instagram post like control is an icon-only button (resolved via element ref like 'e1'), not a text label — clicking it in the post action bar toggles the heart, and capturing a screenshot after the click is the only reliable success evidence.
- (2026-11-18) On Instagram post pages there is no Follow control in the action bar; following the author requires a separate step (profile page or author header), so a like-only action list leaves the follow half of the goal unmet.
- (2026-11-18) On Instagram, direct navigation to /p/<shortcode>/ reliably renders the reel/post view with like/comment/share controls; success is proven by the like button's aria-label flipping from 'Like' to 'Unlike' (filled heart) and the profile Follow button flipping to 'Following'/'Requested'.
- (2026-11-18) Instagram profile and reel pages lazy-load action buttons; take a fresh screenshot after each state change and re-check the aria-label rather than trusting the first capture, since early shots can show stale Follow/Like states.
- (2026-11-18) Instagram post like state is proven by the button's aria-label flipping from "Like" to "Unlike"; the Follow button similarly flips "Follow" → "Following" (or "Requested" for private accounts) — verify via that label change rather than the heart turning red in a screenshot.
- (2026-11-18) On Instagram post permalinks the like/comment/share buttons sit in a row directly under the image; clicking by ref (e.g. 'e1' for the leftmost heart) works, but the same ref index shifts once a login or "Log in to like" modal appears, so re-snapshot after dismissing overlays.
