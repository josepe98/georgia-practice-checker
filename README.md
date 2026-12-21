# georgia-practice-checker

A Python scraper that monitors Playground Pediatrics, Zarminali Pediatrics, US Pediatric Partners, and Playground recruiting activity for new Georgia practice locations and emails a weekly report.

## What it does

- Scrapes Playground Pediatrics and Zarminali locations pages for Georgia practices
- Monitors US Pediatric Partners: Georgia brands on the homepage ("View Our Brands in" section) and Georgia office pins on their embedded uMap (OpenStreetMap) location map
- Monitors Paylocity recruiting for Playground Management job postings in Georgia
- Resolves practice brand from job detail pages to handle ambiguous location names
- Compares against saved state to detect new practices and sites
- Sends a formatted email report every Monday with current practices and open job postings
- Highlights new additions with an alert in the subject line (`🔔 New Georgia Practice Detected!`)
- Tags de novo practice sites when detected through recruiting
- Scans each source independently: if one site fails or blocks the scraper, the others are still scanned and reported. The email is marked `⚠️ PARTIAL`, the failed source shows its last known list, and the run still counts as failed (no heartbeat, so the watchdog alerts)
- Sends error alerts with stack traces if the script fails

## Stack

Python 3, `requests`, `beautifulsoup4`, SMTP, regex (for JSON extraction from embedded page data)

## Setup

1. Copy the example config and fill in your SMTP credentials:
   ```bash
   cp georgia_checker_config.example.json georgia_checker_config.json
   ```
2. Install dependencies:
   ```bash
   pip install requests beautifulsoup4
   ```
3. Run manually:
   ```bash
   python3 georgia_practice_checker.py
   ```
   
   Flags:
   - `--force` — Bypass duplicate-fire guard and send report even if already run today
   - `--watchdog` — Run the missed-run detector (monitors for incomplete Monday runs)

## Schedule (macOS)

The plists run the script with `/Users/erikjosephson/.venv/bin/python` (not the macOS system Python); edit that path if your interpreter lives elsewhere.

Copy the included LaunchAgent plists to `~/Library/LaunchAgents/`:
- `com.erikjosephson.georgiapracticechecker.plist` — Runs the scanner every Monday at 7:00 AM
- `com.erikjosephson.georgiapracticechecker.watchdog.plist` — Monitors for missed runs (polls every 5 minutes)

The watchdog alerts the admin if a Monday run doesn't complete successfully, enabling reliable alerting even when the scanner fails on a dead network.

## License

MIT
