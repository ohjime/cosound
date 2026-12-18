# Why the player sometimes showed the wrong tab

You could open **SYSTEM**, see the room map, and still have **LIBRARY**
highlighted. Sometimes the page even said the server had failed to send a
panel that was already on screen.

The browser was running the same code twice. The first copy opened the
new tab. The second thought the switch had failed and tried to put the
old tab back. Which message you saw depended on whether the animation
had finished when the response arrived.

This also explains two confusing details.

- Going back to your original tab cancels the pending request. The second
  copy could mistake that cancellation for a lost connection.
- **Try again** did nothing when the panel was already open. The dashboard
  deliberately avoids reloading an open panel so it can keep unsaved edits.

## What changed

The page and the dashboard now use the same web address for each JavaScript
file. The browser runs it once. If you had the page open during the update,
save any edits and reload the page once to get the fix.

## How to check a release

1. Open LIBRARY, then SYSTEM. The highlighted tab and the room map should
   agree. There should be no warning.
2. Go back to LIBRARY, then quickly press SYSTEM, PLAYING and LIBRARY.
   The last selection should stay active without a connection warning.
3. If a request really takes 12 seconds and times out, record the tab,
   time and request duration. That needs a separate investigation.

## Implementation notes

Vite gives each bundle a filename based on its contents. Django used to
add a second hash to the entry script in the HTML. The dashboard imported
that same script using Vite's original filename. Browsers treat different
URLs as separate modules, even when their contents match.

[The Vite integration](../../src/server/src/config/vite.py) keeps Vite's
JavaScript URLs in HTML and module preloads. WhiteNoise keeps long-term
caching for those versioned scripts and its usual rules for Django assets.
Keep the original Vite files available after `collectstatic` because the
bundles also import each other directly.

The development server skipped the extra hash. To check the production
case locally, run `npm run build` in `src/server/vite`, then run
`uv run --with playwright python main.py test config.test_vite dashboard.browser_tabs`
in `src/server/src` with the local test database, Redis and Chrome available.
The slow SYSTEM test collects the files, checks the browser fetched one
entry script and verifies the final selection and message.
