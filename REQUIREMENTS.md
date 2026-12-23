# Georgia Practice Checker — Requirements

## Purpose
Monitor pediatric practice group websites for new Georgia locations and send a weekly email report. Alert immediately (via subject line) when a new practice is detected.

## Functional Requirements

1. **Scrape Playground Pediatrics** (`https://www.playgroundpediatrics.com/our-practices`) for Georgia practice names.
2. **Scrape Zarminali** (`https://zarminali.com/locations`) for Georgia location names.
3. **Monitor Paylocity recruiting** for Playground Management job postings to detect new Georgia sites. Resolve practice brand via job detail page to handle cases where `LocationName` is ambiguous (e.g., city/state instead of brand). Tag de novo sites.
3a. **Scrape US Pediatric Partners** (`https://uspediatricpartners.com/`) for Georgia presence, from two signals: (a) brand logos listed under Georgia in the homepage "View Our Brands in" section (brand names normalized from logo alt text/filenames), and (b) office pins with Georgia addresses on the embedded uMap location map (`https://umap.openstreetmap.fr/en/map/uspp-map_1111188` — datalayer ids discovered from the map page at runtime).
4. **Detect new practices and sites** by comparing current scrape results against previously saved state. For job-based detection, only flag as new if the site location is previously unseen AND either flagged as de novo OR the resolved brand is not already on the main practices page. When a state key is missing from saved state (first run after a new source is added), treat that source as first-tracked and do not flag its current entries as new.
5. **Send an email report** after every run containing:
   - A new-practice alert section (if any new practices, locations, brands, or sites were found and it is not the first run)
   - The full current list of Georgia practices/brands/offices from all monitored sites
   - A list of current Georgia job postings from Playlocity recruiting, grouped by brand and location
   - Source URLs
6. **Email subject** should be `"Georgia Pediatric Practice Report"` normally, or `"🔔 New Georgia Practice Detected!"` when new entries are found.
7. **Persist state** to `georgia_practices_state.json` after each run (including tracked job locations, USPP brands, and USPP map locations) so future runs can detect changes.
8. **Run weekly** — every Monday at 7:00 AM via macOS LaunchAgent.
9. **Send an error alert email** to the admin if any unhandled exception prevents the main report email from firing. The error email must include the exception message and full stack trace.
10. **Survive missed runs** — detect when a Monday run does not complete successfully (no heartbeat) and alert the admin after 07:45 Monday local time if not already alerted for that week.
11. **Isolate source failures** — a failure in one source must not stop the others being scanned. When some (not all) sources fail: send the report with the subject prefixed `⚠️ PARTIAL (N of 5 sources failed) — `, list the failed sources at the top, show each failed source's last known list marked as not re-checked, leave that source's saved state unchanged (so nothing is falsely flagged as new when it recovers), send the admin an error email with each traceback, do **not** write the heartbeat, and exit non-zero. When every source fails, send only the error email.

## Non-Functional Requirements

- Email sent via Fastmail SMTP (configured in `georgia_checker_config.json`)
- Config file must not be committed with real credentials — use `georgia_checker_config.example.json` as a template
- Script must be runnable manually for testing
- Errors and output logged to `georgia_checker.log`
- **Network resilience:** script must wait up to 10 minutes for DNS resolution before scraping, to survive wake-time network delays
- **Heartbeat tracking:** record timestamp of last successful run in `.last_scanner_success` to enable duplicate-fire guard and watchdog monitoring
- **Duplicate-fire guard:** exit early without sending duplicate emails if the script already ran today (bypassed with `--force` flag)
- **Watchdog monitor:** run a separate watchdog process (`georgia_practice_checker.py --watchdog`) via LaunchAgent every 5 minutes to detect missed Monday runs and alert the admin once per missed week

## Configuration

| Key | Description |
|-----|-------------|
| `smtp_host` | SMTP server hostname |
| `smtp_port` | SMTP port (587 for STARTTLS) |
| `smtp_user` | SMTP login username |
| `smtp_password` | App-specific password |
| `from_email` | Sender address |
| `to_email` | Recipient address |
| `admin_email` | Error alert recipient (optional — falls back to `to_email`) |

## Dependencies

- Python 3
- `requests` (HTTP fetching)
- `beautifulsoup4` (HTML parsing)
- `re` (regex for JSON extraction from embedded `window.pageData` blobs)
