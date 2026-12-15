# Beacon — free cloud setup (GitHub Actions + GitHub Pages)

Everything runs in GitHub's cloud for **free**. Nothing runs on your laptop or Mac.
A scheduled Action logs into Beacon every hour, scrapes the dashboard, recomputes, and
commits fresh data. GitHub Pages serves the app. Your iPhone opens the Pages URL and you
**Add to Home Screen** — it stays current on its own.

```
  GitHub Action (hourly)  →  logs in + scrapes Beacon  →  commits iphone_data.json
                                                                 │
  GitHub Pages serves docs/  ◄─────────────────────────────────┘
                                                                 │
  iPhone Home Screen (PWA)  ──fetches──►  docs/iphone_data.json
```

## One-time setup (~10 minutes, all on github.com — phone or laptop, doesn't matter)

1. **Create a free GitHub account** (if you don't have one) and a **new repository**, e.g. `beacon`.
2. **Upload these files** into the repo (keep the folder layout): drag the whole folder into
   the repo's "Add file → Upload files", or push with git.
3. **Add your Beacon login as secrets** (encrypted; never shown in logs or the page):
   Repo → **Settings → Secrets and variables → Actions → New repository secret**:
   - `BEACON_USER` = your Beacon login ID
   - `BEACON_PASS` = your Beacon password
4. **Enable Pages:** Repo → **Settings → Pages** → Source = **Deploy from a branch**,
   Branch = **main**, Folder = **/docs** → Save. After a minute it gives you a URL like
   `https://<you>.github.io/beacon/`.
5. **Run it once now:** Repo → **Actions → "Beacon hourly collect" → Run workflow**.
   Watch it finish green. It will commit a fresh `docs/iphone_data.json`.
6. **On your iPhone:** open the Pages URL in Safari → Share → **Add to Home Screen**.
   Tap the ↻ button any time to reload the latest; it also refreshes itself on load.

From then on the Action runs **every hour at :35 UTC** on its own. (GitHub schedules are UTC
and best-effort, so it can drift a few minutes — fine for hourly sales.)

## Honest notes
- **Your Beacon login lives in GitHub Secrets** (encrypted, not printed, not in the page).
  You're using your dad's authorized account — just know the credential sits in your GitHub.
- **Keep the repo PRIVATE** if you don't want the sales numbers public: free Actions minutes
  for private repos are 2,000/month and an hourly run uses well under that. **But** GitHub Pages
  on a *private* repo needs a paid plan — so for a **100% free** setup the repo must be **public**,
  which means `docs/iphone_data.json` (the sales figures) is readable by anyone who finds the URL.
  For a pitch prototype that's usually fine; if it must stay private, you'd need a paid Pages plan
  or a different host.
- **The Playwright login is unverified against the live portal from where this was built** (that
  environment can't reach Beacon). The scraper uses the selectors that worked when the dashboard
  was captured manually. If the first Action run fails at login, open the run log — if the login
  form's field names differ, tell me and I'll adjust `capture_portal.py`.
- The ↻ button on the Pages app **reloads the latest hourly data** (it can't trigger a brand-new
  live scrape from a public page). The hourly Action is what keeps it fresh.

## To change the schedule
Edit `.github/workflows/collect.yml` → the `cron:` line. `35 * * * *` = every hour at :35 UTC.
