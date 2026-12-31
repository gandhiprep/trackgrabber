# Design review

A change people can see doesn't go live until someone who didn't build it has looked at every screen it touches. The release build checks for the review and stops without it, and the version already live stays up. Bug testing doesn't count as a design review. This is here because two ad pages went live on 2026-12-30 fully bug tested, and Jai was the first one to look at the design.

Changes nobody can see (server code, tests, docs, comments, tracking lines) pass on their own.

## If you built the change

1. Finish the work and look at it yourself first, at phone and desktop size.
2. Run `python3 scripts/design_review.py start 2027-01-05-short-name --builder "your thread"`. It lists the files and the screens that show them in `review.json`.
3. In `review.json`, fill in `what`, a real `url` for each screen, and one more entry per state a person can reach: after a tap, typing, loading, empty, error, done. Use `steps` for the ones you have to tap to.
4. Run the site locally with real content in it, never short made-up text (made-up feedback hid that the real feedback filled a whole screen). Then `node scripts/design_shots.mjs 2027-01-05-short-name http://localhost:3000`.
5. Give the reviewer the prompt below. It has to be a separate agent with a fresh start. Don't tell it what you think of the design.
6. Fix what it finds. Then run `start` again with the same name. That clears the screenshots and answers, because they were about the old version, and keeps the findings. Take new screenshots and have the reviewer look again.
7. Commit the `design-review/` folder with the change. `python3 scripts/design_review.py check` says if anything is missing.

Never fill in the answers yourself, write a review for screens nobody opened, or edit `baseline.json`, `config.json` or the check to get past it. Changing what counts as visible needs Jai's yes. If the site is broken and there's no time, go back to the last version. That needs no review.

## Prompt for the reviewer

```
You are reviewing a design you didn't build. Bugs are someone else's job. Jai owns this product, and is quick to notice pages
that are wordy, cramped or look AI-made. Your job is to catch what Jai would catch, before Jai sees it.

The change: [one line]. Who sees it: [for example, a college student who tapped an Instagram ad and has never heard of us].
Review: design-review/[NAME]/review.json, with the screenshots next to it. The site is running at [URL].
Design rules for this product: [path to the kit]. What Jai has said about it: [Jai's own words, quoted]. What people see right
before this: [the ad or page they come from]. Don't read the code.

Open every screenshot at full size, phone and desktop, one at a time. A phone screen ends 664 pixels down and a desktop one 900 down, so anything below
that isn't seen without scrolling. Then use the page yourself at both sizes, and add an entry with screenshots for any state
that's missing. Read each screen as that person, in order, and answer these for the whole change:

words       Could a line go without anyone missing it? Is there anything to read before they can do something?
space       Does it use the whole screen? Is it cramped at the top with empty space below, or is the type small with room to spare?
hierarchy   What does the eye go to first, and is that the one thing this screen is for?
value_prop  Can they tell what this is and why they'd care, on the first screen and on every step after it?
furniture   Is there a menu, footer, banner or link that doesn't belong here, such as the normal site footer inside a game?
ai_look     Would someone guess AI made this? Matching cards, stat boxes, small labels over headings, stock phrases, middle dots,
            em dashes, italics for effect, a headline any competitor could use.

Be picky. A clean first review is rare. Judge what's there, not how much work it was.

Fill in review.json:
- reviewer: who you are. It can't be the builder.
- findings: one per problem, with the screen, what is wrong, how to fix it, severity (blocker, major or minor) and status open.
  Major means Jai would send it back. When you look again after the fixes, set status to fixed only if you can see it's fixed.
- answers: pass true only if nothing blocker or major is left for that question on any screen. In why, name what you saw on which
  screen. "Looks good" doesn't count.
Reply with the findings, worst first.
```
