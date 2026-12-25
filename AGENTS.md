Push small atomic Conventional Commits directly to main. Inspect UI changes in local Chromium.

Use `pnpm test:tear` for the full Tear suite (200 trials, up to four workers, one per available CPU). During parallel work, run only the affected models with `pnpm test:tear --jobs 1 <file.tear.ts>`. Share one full run per checkout after changes land.
