#!/usr/bin/env python3
"""
Checks two pediatrics websites for Georgia practices and emails a report.
Detects when new practices are added.
"""

import json
import os
import re
import smtplib
import socket
import subprocess
import sys
import time
import traceback
from datetime import date, datetime, time as dtime, timedelta
from email.mime.text import MIMEText
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests
from bs4 import BeautifulSoup

SCRIPT_DIR = Path(__file__).parent
STATE_FILE = SCRIPT_DIR / "georgia_practices_state.json"
CONFIG_FILE = SCRIPT_DIR / "georgia_checker_config.json"
HEARTBEAT_FILE = SCRIPT_DIR / ".last_scanner_success"
ALERT_SENT_FILE = SCRIPT_DIR / ".heartbeat_alert_sent_for"
WATCHDOG_POLL_FILE = SCRIPT_DIR / ".watchdog_last_poll"

# Scheduled fire is Monday 07:00; the run is due complete by 07:45 even with
# the full network-wait window. The watchdog only alerts after this cutoff.
WATCHDOG_MONDAY_CUTOFF = dtime(7, 45)
# Skip watchdog polls this soon after boot/wake: launchd replays a missed
# Monday fire at wake, and the scanner needs time to finish before we can
# call the heartbeat missing.
WAKE_GRACE_SECONDS = 600

PLAYGROUND_JOBS_URL = (
    "https://recruiting.paylocity.com/recruiting/jobs/All/"
    "6e778039-ca42-42cf-a3f1-7f072a4a3317/Playground-Management"
)
PLAYGROUND_JOB_DETAIL_URL = (
    "https://recruiting.paylocity.com/recruiting/jobs/Details/{job_id}"
)

# The five scans a run performs, keyed for failure tracking. Each can fail on
# its own without stopping the others (see run_scanner).
SOURCE_LABELS = {
    "playground": "Playground Pediatrics",
    "zarminali": "Zarminali",
    "jobs": "Playground recruiting (Paylocity)",
    "uspp_brands": "US Pediatric Partners (homepage brands)",
    "uspp_offices": "US Pediatric Partners (location map)",
}
SOURCE_STATE_KEYS = {
    "playground": "playground",
    "zarminali": "zarminali",
    "jobs": "playground_jobs_locations",
    "uspp_brands": "uspp_brands",
    "uspp_offices": "uspp_map_locations",
}

USPP_HOME_URL = "https://uspediatricpartners.com/"
# USPP has no locations page; its homepage embeds a uMap (OpenStreetMap) of
# offices. The map id is stable; its datalayer ids are discovered at runtime.
USPP_MAP_ID = "1111188"
USPP_MAP_URL = f"https://umap.openstreetmap.fr/en/map/uspp-map_{USPP_MAP_ID}"
USPP_DATALAYER_URL = (
    "https://umap.openstreetmap.fr/en/datalayer/" + USPP_MAP_ID + "/{layer_id}/"
)


def load_config():
    if not CONFIG_FILE.exists():
        print(f"ERROR: Config file not found at {CONFIG_FILE}")
        print("Create it with your email settings. See georgia_checker_config.example.json")
        sys.exit(1)
    with open(CONFIG_FILE) as f:
        return json.load(f)


def load_previous_state():
    if STATE_FILE.exists():
        with open(STATE_FILE) as f:
            return json.load(f)
    return {"playground": [], "zarminali": [], "playground_jobs_locations": [],
            "uspp_brands": [], "uspp_map_locations": []}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def scrape_playground_georgia():
    """Scrape Playground Pediatrics for Georgia practices."""
    url = "https://www.playgroundpediatrics.com/our-practices"
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    practices = []
    in_georgia = False

    # The site uses headers for states and divs for practices.
    # Walk through all elements looking for Georgia section.
    seen = set()
    for el in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "li", "p", "div"]):
        text = el.get_text(strip=True)
        tag = el.name

        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            in_georgia = "georgia" in text.lower()
        elif in_georgia and text:
            # Skip link/button text and state names
            if text in ("Visit Practice Website", "Georgia", "North Carolina",
                        "Pennsylvania", "Tennessee", "Alabama", "Florida",
                        "South Carolina", "Virginia", "Texas"):
                continue
            # Skip city/state lines (e.g. "Marietta, GA")
            if re.search(r',\s*[A-Z]{2}$', text):
                continue
            # Skip long descriptions and concatenated parent divs
            if len(text) > 80:
                continue
            if len(text) <= 3:
                continue
            if text not in seen:
                seen.add(text)
                practices.append(text)

    return practices


def scrape_zarminali_georgia():
    """Scrape Zarminali for Georgia locations, returning clinic names only."""
    url = "https://zarminali.com/locations"
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    page_text = soup.get_text()
    lines = [line.strip() for line in page_text.split("\n") if line.strip()]

    # Lines to skip — button labels and badges, not location names. Compared
    # case-insensitively: the site has varied the capitalisation of these.
    SKIP_LINES = {s.lower() for s in (
        "Make an Appointment", "Book An Appointment", "Book a Tour",
        "View Location", "Join Priority List", "Coming Soon",
        "Walk-ins welcome", "Offers Telehealth",
        "Primary Care", "Urgent Care", "Primary Care Urgent Care",
    )}

    state_keywords = {
        "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado",
        "Connecticut", "Delaware", "Florida", "Hawaii", "Idaho",
        "Illinois", "Indiana", "Iowa", "Kansas", "Kentucky", "Louisiana",
        "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota",
        "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada",
        "New Hampshire", "New Jersey", "New Mexico", "New York",
        "North Carolina", "North Dakota", "Ohio", "Oklahoma", "Oregon",
        "Pennsylvania", "Rhode Island", "South Carolina", "South Dakota",
        "Tennessee", "Texas", "Utah", "Vermont", "Virginia", "Washington",
        "West Virginia", "Wisconsin", "Wyoming", "District of Columbia",
        "Washington, D.C."
    }

    in_georgia = False
    location_names = []

    for line in lines:
        if line == "Georgia":
            in_georgia = True
            continue
        if not in_georgia:
            continue
        if line in state_keywords:
            break
        if line.lower() in SKIP_LINES:
            continue
        # Skip address lines (contain street/city/state abbreviations and digits)
        if re.search(r'\b(GA|Ave|Rd|St|Dr|Blvd|NE|NW|SE|SW)\b', line) and re.search(r'\d', line):
            continue
        # Skip phone numbers
        if re.search(r'\(\d{3}\)\s*\d{3}-\d{4}', line):
            continue
        location_names.append(line)

    return location_names


def _clean_uspp_brand(raw):
    """Normalize a USPP brand identifier taken from a logo's alt/filename.

    The homepage identifies brands only by logo images whose alt text is the
    uploaded filename (e.g. "bright logo-334w", "Georgia Health Partners").
    """
    name = unquote(raw)
    name = re.sub(r"\.(png|jpe?g|webp|svg|gif)$", "", name, flags=re.I)
    name = re.sub(r"-\d+w$", "", name)  # HubSpot width suffix, e.g. "-334w"
    name = re.sub(r"\b(logos?)\b", " ", name, flags=re.I)
    name = re.sub(r"[\s_]+", " ", name).strip(" -_")
    if name.islower():
        name = name.title()
    return name


def scrape_uspp_georgia_brands():
    """Scrape the USPP homepage for brands listed under Georgia.

    The 'Our Locations' section has one box per state: an h5 'View Our Brands
    in', an h2 with the state name, then one logo (sometimes linked) per brand.
    """
    resp = requests.get(USPP_HOME_URL, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    brands = []
    for box in soup.find_all("div", class_="processcva_text"):
        h5 = box.find("h5")
        h2 = box.find("h2")
        if not h5 or not h2:
            continue
        if "view our brands" not in h5.get_text(strip=True).lower():
            continue
        if h2.get_text(strip=True).lower() != "georgia":
            continue
        for img in box.find_all("img"):
            raw = img.get("alt") or Path(urlparse(img.get("src", "")).path).name
            name = _clean_uspp_brand(raw)
            if name and name not in brands:
                brands.append(name)
    return brands


def scrape_uspp_map_georgia():
    """Scrape the USPP uMap for Georgia office pins.

    Pin names are 'Brand - City' style; descriptions hold the street address
    ('..., Atlanta, GA 30303 | +1 ...'), which is what we filter on. Datalayer
    ids are read from the map page so layer changes don't break us.
    """
    resp = requests.get(USPP_MAP_URL, timeout=30)
    resp.raise_for_status()
    # The page embeds its settings as HTML-escaped JSON; datalayer ids are the
    # only UUID-shaped "id" values in it.
    layer_ids = []
    for lid in re.findall(
            r"&quot;id&quot;: ?&quot;([0-9a-f]{8}-[0-9a-f-]{27})&quot;",
            resp.text):
        if lid not in layer_ids:
            layer_ids.append(lid)
    if not layer_ids:
        raise RuntimeError("USPP map page had no datalayer ids — layout changed?")

    offices = set()
    for lid in layer_ids:
        lresp = requests.get(USPP_DATALAYER_URL.format(layer_id=lid), timeout=30)
        lresp.raise_for_status()
        for feature in lresp.json().get("features", []):
            props = feature.get("properties", {})
            name = (props.get("name") or "").strip()
            desc = " ".join(
                str(props.get(k) or "") for k in ("description", "desc", "cmt")
            )
            m = re.search(r",\s*([A-Za-z .'-]+),\s*GA\b", desc)
            if m:
                offices.add(f"{name} ({m.group(1).strip()}, GA)")
            # Some pins have no description, and pin names carry the state
            # without a comma (e.g. "Kidzcare ... - Burlington NC").
            elif re.search(r"\bGA\b", name) or re.search(r"\bGA\s+\d{5}", desc):
                offices.add(name)
    return sorted(offices)


def _fetch_job_brand(job_id):
    """Fetch a Paylocity job detail page and return the brand (`moduleName`).

    Returns None on any failure — callers should treat None as 'unknown brand'.
    """
    try:
        resp = requests.get(
            PLAYGROUND_JOB_DETAIL_URL.format(job_id=job_id),
            timeout=30,
        )
        resp.raise_for_status()
        m = re.search(
            r"window\.pageData\s*=\s*(\{.*?\});",
            resp.text,
            re.DOTALL,
        )
        if not m:
            return None
        return json.loads(m.group(1)).get("moduleName") or None
    except Exception as exc:
        print(f"  WARN: could not resolve brand for job {job_id}: {exc}")
        return None


def scrape_playground_jobs_georgia():
    """Scrape Paylocity recruiting page for Playground Management GA jobs.

    The list page embeds all jobs as a `window.pageData = {...}` JSON blob,
    but its `LocationName` field is sometimes the city/state instead of the
    practice brand (e.g. "Warner Robins, GA" actually = Cornerstone Medical
    Associates). The per-job detail page exposes the brand cleanly in
    `window.pageData.moduleName`, so we fetch one detail page per GA job.

    Returns a list of job dicts (sorted by brand, location, title) with keys:
      title, location, brand, is_de_novo, published (YYYY-MM-DD).
    `location` stays as the per-site identifier (preserves distinct de novo
    sites that share a brand); `brand` is the canonical practice name.
    """
    resp = requests.get(PLAYGROUND_JOBS_URL, timeout=30)
    resp.raise_for_status()
    m = re.search(
        r"window\.pageData\s*=\s*(\{.*?\});\s*</script>",
        resp.text,
        re.DOTALL,
    )
    if not m:
        return []
    data = json.loads(m.group(1))

    jobs = []
    for j in data.get("Jobs", []):
        loc = j.get("JobLocation") or {}
        if loc.get("State") != "GA":
            continue
        location = j.get("LocationName") or loc.get("Name") or ""
        brand = _fetch_job_brand(j.get("JobId"))
        jobs.append({
            "title": j.get("JobTitle", ""),
            "location": location,
            "brand": brand,
            "is_de_novo": "(De Novo)" in location,
            "published": (j.get("PublishedDate") or "")[:10],
        })

    jobs.sort(key=lambda j: (j["brand"] or "", j["location"], j["title"]))
    return jobs


def build_email(playground, zarminali, jobs, uspp_brands, uspp_offices,
                new_playground, new_zarminali, new_site_locations,
                new_uspp_brands, new_uspp_offices, failed=None):
    """Build the email body.

    `failed` maps source key -> error text for sources whose scan failed this
    run; their lists are the last known ones carried forward from saved state.
    """
    failed = failed or {}
    stale = "  ⚠️ SCAN FAILED this run — last known list shown, not re-checked:"
    lines = []
    lines.append("Georgia Pediatric Practice Report")
    lines.append("=" * 40)
    lines.append("")

    if failed:
        lines.append(f"⚠️ PARTIAL REPORT — {len(failed)} of {len(SOURCE_LABELS)} "
                     "sources could not be scanned")
        lines.append("-" * 30)
        for key, err in failed.items():
            lines.append(f"  ✗ {SOURCE_LABELS[key]}: {err}")
        lines.append("New practices at these sources would NOT be detected "
                     "this run. Check them manually (links under Sources).")
        lines.append("")

    # New practice alerts
    if (new_playground or new_zarminali or new_site_locations
            or new_uspp_brands or new_uspp_offices):
        lines.append("🔔 NEW PRACTICES DETECTED!")
        lines.append("-" * 30)
        if new_playground:
            lines.append("New on Playground Pediatrics:")
            for p in new_playground:
                lines.append(f"  ★ {p}")
        if new_zarminali:
            lines.append("New on Zarminali:")
            for z in new_zarminali:
                lines.append(f"  ★ {z}")
        if new_site_locations:
            lines.append("New GA sites on Playground (via Paylocity recruiting):")
            for loc in new_site_locations:
                tag = "  ★ [DE NOVO] " if "(De Novo)" in loc else "  ★ "
                lines.append(f"{tag}{loc}")
        if new_uspp_brands:
            lines.append("New Georgia brands on US Pediatric Partners:")
            for b in new_uspp_brands:
                lines.append(f"  ★ {b}")
        if new_uspp_offices:
            lines.append("New GA offices on US Pediatric Partners map:")
            for o in new_uspp_offices:
                lines.append(f"  ★ {o}")
        lines.append("")

    lines.append("Current Georgia Practices — Playground Pediatrics")
    lines.append("-" * 30)
    if "playground" in failed:
        lines.append(stale)
    if playground:
        for p in playground:
            lines.append(f"  • {p}")
    else:
        lines.append("  (none found)")
    lines.append("")

    lines.append("Current Georgia Locations — Zarminali")
    lines.append("-" * 30)
    if "zarminali" in failed:
        lines.append(stale)
    if zarminali:
        for z in zarminali:
            lines.append(f"  • {z}")
    else:
        lines.append("  (none found)")

    lines.append("")
    lines.append("Current Georgia Brands — US Pediatric Partners")
    lines.append("-" * 30)
    if "uspp_brands" in failed:
        lines.append(stale)
    if uspp_brands:
        for b in uspp_brands:
            lines.append(f"  • {b}")
    else:
        lines.append("  (none found)")

    lines.append("")
    lines.append("Current Georgia Offices — US Pediatric Partners (location map)")
    lines.append("-" * 30)
    if "uspp_offices" in failed:
        lines.append(stale)
    if uspp_offices:
        for o in uspp_offices:
            lines.append(f"  • {o}")
    else:
        lines.append("  (none found)")

    lines.append("")
    lines.append("Georgia Job Postings — Playground (Paylocity)")
    lines.append("-" * 30)
    if "jobs" in failed:
        lines.append("  ⚠️ SCAN FAILED this run — job postings not checked")
    elif jobs:
        for j in jobs:
            tag = " [DE NOVO]" if j["is_de_novo"] else ""
            brand = j["brand"] or "?"
            # When the listing's LocationName already matches the brand (e.g. a
            # job at "Jonesboro Pediatrics"), don't repeat it.
            if j["location"] and j["location"] != brand:
                header = f"{brand} — {j['location']}{tag}"
            else:
                header = f"{brand}{tag}"
            lines.append(f"  • {header}")
            lines.append(f"      {j['title']} (posted {j['published']})")
    else:
        lines.append("  (none found)")

    lines.append("")
    lines.append("Sources:")
    lines.append("  https://www.playgroundpediatrics.com/our-practices")
    lines.append("  https://zarminali.com/locations")
    lines.append(f"  {PLAYGROUND_JOBS_URL}")
    lines.append(f"  {USPP_HOME_URL}")
    lines.append(f"  {USPP_MAP_URL}")

    return "\n".join(lines)


def send_email(config, subject, body):
    """Send email via Fastmail SMTP."""
    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = config["from_email"]
    msg["To"] = config["to_email"]

    with smtplib.SMTP(config["smtp_host"], config["smtp_port"]) as server:
        server.starttls()
        server.login(config["smtp_user"], config["smtp_password"])
        server.send_message(msg)


def send_admin_email(config, subject, body):
    """Send an alert to the admin address (falls back to to_email)."""
    admin = config.get("admin_email", config.get("to_email", ""))
    if not admin:
        return
    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = config["from_email"]
    msg["To"] = admin
    with smtplib.SMTP(config["smtp_host"], config["smtp_port"]) as server:
        server.starttls()
        server.login(config["smtp_user"], config["smtp_password"])
        server.send_message(msg)


def send_error_email(config, error):
    """Send an error alert when the main report email can't fire."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    try:
        send_admin_email(
            config,
            f"[Georgia Checker] ERROR – {now}",
            f"Georgia practice checker failed at {now}:\n\n{error}",
        )
        print("Error email sent.")
    except Exception as exc:
        print(f"Could not send error email: {exc}")


def read_date_file(path):
    """Read an ISO date from a marker file; None if missing/unparseable."""
    try:
        return date.fromisoformat(path.read_text().strip())
    except (OSError, ValueError):
        return None


def wait_for_network(host="www.playgroundpediatrics.com", tries=40, delay=15):
    """Block until DNS resolves, up to tries*delay seconds.

    The Monday fire is usually replayed seconds after the Mac wakes, before
    Wi-Fi is up — every run then dies on NameResolutionError (and the error
    email dies with it). Waiting out the network beats failing instantly.
    """
    for attempt in range(tries):
        try:
            socket.getaddrinfo(host, 443)
            if attempt:
                print(f"Network up after ~{attempt * delay}s.")
            return True
        except OSError:
            if attempt == 0:
                print(f"Network not ready (DNS failing) — retrying for up to "
                      f"{tries * delay // 60} min...")
            time.sleep(delay)
    return False


def seconds_since_wake():
    """Seconds since the most recent boot or wake-from-sleep; None if unknown."""
    try:
        ref = 0
        for key in ("kern.boottime", "kern.waketime"):
            out = subprocess.check_output(["sysctl", "-n", key], text=True)
            m = re.search(r"sec = (\d+)", out)
            if m:
                ref = max(ref, int(m.group(1)))
        if not ref:
            return None
        return time.time() - ref
    except Exception:
        return None


def run_watchdog(config):
    """Alert admin if the Monday scan never wrote a fresh heartbeat.

    Runs every 5 min via its own launchd job (StartInterval, not calendar-
    based, so it can't be lost to the wedged-calendar-registration failure
    mode). Because it polls all day, the alert email goes out as soon as
    network is available — unlike the scanner's own error email, which dies
    in the same outage that killed the scrape. One alert per missed Monday.
    """
    now = datetime.now()
    WATCHDOG_POLL_FILE.write_text(now.isoformat(timespec="seconds"))

    due_monday = now.date() - timedelta(days=now.date().weekday())
    if now.date() == due_monday and now.time() < WATCHDOG_MONDAY_CUTOFF:
        return  # scheduled run hasn't had its chance yet

    since_wake = seconds_since_wake()
    if since_wake is not None and since_wake < WAKE_GRACE_SECONDS:
        return  # just woke — launchd may be replaying the scan right now

    heartbeat = read_date_file(HEARTBEAT_FILE)
    if heartbeat is not None and heartbeat >= due_monday:
        return  # healthy
    if read_date_file(ALERT_SENT_FILE) == due_monday:
        return  # already alerted for this miss

    uid = os.getuid()
    subject = f"[Georgia Checker] Scanner did NOT run on Monday {due_monday}"
    body = (
        f"The Georgia practice checker has no successful run recorded for "
        f"Monday {due_monday}.\n"
        f"Last successful run: {heartbeat or 'never'}.\n\n"
        f"Check the log:\n  tail -40 {SCRIPT_DIR / 'georgia_checker.log'}\n\n"
        f"Recovery (runs the scan now):\n"
        f"  launchctl kickstart gui/{uid}/com.erikjosephson.georgiapracticechecker\n"
    )
    try:
        send_admin_email(config, subject, body)
    except Exception as exc:
        # Leave ALERT_SENT_FILE unwritten so the next poll retries.
        print(f"{now:%Y-%m-%d %H:%M} watchdog: could not send alert: {exc}")
        return
    ALERT_SENT_FILE.write_text(due_monday.isoformat())
    print(f"{now:%Y-%m-%d %H:%M} watchdog: heartbeat missing for "
          f"{due_monday} — alert sent.")


def run_scanner(config, force=False):
    today = date.today()
    if not force and read_date_file(HEARTBEAT_FILE) == today:
        # launchd replays a missed calendar fire at the next wake even when
        # the run already happened — without this guard that means a
        # duplicate report email.
        print(f"{datetime.now():%Y-%m-%d %H:%M} Already ran successfully "
              f"today — duplicate fire ignored (--force to rerun).")
        return

    print(f"=== Run started {datetime.now():%Y-%m-%d %H:%M:%S} ===")
    if not wait_for_network():
        print("ERROR: network never came up — giving up. "
              "The watchdog will alert if this was the Monday run.")
        sys.exit(1)

    failures = {}  # source key -> (label, exception, traceback text)

    def attempt(key, fn):
        """Run one scraper; a failure is recorded, never raised, so one
        blocked or broken site can't stop the other sources being scanned."""
        label = SOURCE_LABELS[key]
        print(f"Scraping {label}...")
        try:
            return fn()
        except Exception as exc:
            print(f"  ERROR: {label} failed: {exc}")
            failures[key] = (label, exc, traceback.format_exc())
            return None

    try:
        playground = attempt("playground", scrape_playground_georgia)
        if playground is not None:
            print(f"  Found {len(playground)} Georgia practice(s)")

        zarminali = attempt("zarminali", scrape_zarminali_georgia)
        if zarminali is not None:
            print(f"  Found {len(zarminali)} Georgia location(s)")

        jobs = attempt("jobs", scrape_playground_jobs_georgia)
        if jobs is not None:
            job_locations = sorted({j["location"] for j in jobs if j["location"]})
            print(f"  Found {len(jobs)} GA job(s) across {len(job_locations)} location(s)")

        uspp_brands = attempt("uspp_brands", scrape_uspp_georgia_brands)
        if uspp_brands is not None:
            print(f"  Found {len(uspp_brands)} Georgia brand(s)")

        uspp_offices = attempt("uspp_offices", scrape_uspp_map_georgia)
        if uspp_offices is not None:
            print(f"  Found {len(uspp_offices)} Georgia office(s)")

        failure_report = "\n\n".join(
            f"--- {label} ---\n{exc}\n\n{tb}"
            for label, exc, tb in failures.values()
        )

        if len(failures) == len(SOURCE_LABELS):
            print("ERROR: every source failed — no report sent.")
            send_error_email(
                config, f"Every source failed; no report was sent.\n\n{failure_report}")
            sys.exit(1)

        previous = load_previous_state()
        is_first_run = not STATE_FILE.exists()

        # A failed source carries its last known list forward: the report shows
        # it (marked as stale), it yields no "new" detections this run, and the
        # saved state is unchanged for it, so nothing is falsely flagged as new
        # once the source recovers.
        if playground is None:
            playground = previous.get("playground", [])
        if zarminali is None:
            zarminali = previous.get("zarminali", [])
        if jobs is None:
            jobs = []
            job_locations = previous.get("playground_jobs_locations", [])
        if uspp_brands is None:
            uspp_brands = previous.get("uspp_brands", [])
        if uspp_offices is None:
            uspp_offices = previous.get("uspp_map_locations", [])

        new_playground = [p for p in playground if p not in previous.get("playground", [])]
        new_zarminali = [z for z in zarminali if z not in previous.get("zarminali", [])]
        # Treat the jobs section as "first run" if its state key is missing — avoids
        # flagging every current GA hiring location as new the first time this runs.
        jobs_previously_tracked = "playground_jobs_locations" in previous
        # A job points at a new site if its location is one we haven't seen AND
        # either it's flagged "(De Novo)" or its resolved brand isn't already on
        # the practices page (e.g. Jonesboro Pediatrics) — postings at existing
        # acquired practices (e.g. Cornerstone-branded Warner Robins jobs) are
        # not "new sites" even when the LocationName looks unfamiliar.
        known_brands = set(playground)
        seen_locations = set(previous.get("playground_jobs_locations", []))
        new_site_locations = sorted({
            j["location"] for j in jobs
            if j["location"]
            and j["location"] not in seen_locations
            and (j["is_de_novo"] or (j["brand"] and j["brand"] not in known_brands))
        }) if jobs_previously_tracked else []

        # Same first-tracking guard for the USPP keys: when the key is absent
        # from saved state (first run after USPP was added to the scanner),
        # don't flag every current entry as new.
        new_uspp_brands = [
            b for b in uspp_brands if b not in previous["uspp_brands"]
        ] if "uspp_brands" in previous else []
        new_uspp_offices = [
            o for o in uspp_offices if o not in previous["uspp_map_locations"]
        ] if "uspp_map_locations" in previous else []

        subject = "Georgia Pediatric Practice Report"
        if not is_first_run and (new_playground or new_zarminali
                                 or new_site_locations
                                 or new_uspp_brands or new_uspp_offices):
            subject = "🔔 New Georgia Practice Detected!"
        if failures:
            subject = (f"⚠️ PARTIAL ({len(failures)} of {len(SOURCE_LABELS)} "
                       f"sources failed) — {subject}")

        body = build_email(
            playground, zarminali, jobs, uspp_brands, uspp_offices,
            new_playground if not is_first_run else [],
            new_zarminali if not is_first_run else [],
            new_site_locations if not is_first_run else [],
            new_uspp_brands if not is_first_run else [],
            new_uspp_offices if not is_first_run else [],
            failed={key: str(exc) for key, (_, exc, _) in failures.items()},
        )

        print("Sending email...")
        send_email(config, subject, body)
        print("Email sent.")

        if failures and is_first_run:
            # No earlier lists to carry forward: saving now would record the
            # failed sources as empty and flag everything as new next run.
            print("State NOT saved (first run with failed sources).")
        else:
            state = {
                "playground": playground,
                "zarminali": zarminali,
                "playground_jobs_locations": job_locations,
                "uspp_brands": uspp_brands,
                "uspp_map_locations": uspp_offices,
            }
            # Never create a key for a failed source: a missing key is what
            # triggers the first-tracking guards above.
            for key in failures:
                state_key = SOURCE_STATE_KEYS[key]
                if state_key not in previous:
                    del state[state_key]
            save_state(state)
            print("State saved.")

        if failures:
            # A partial run is not a success: no heartbeat, non-zero exit, and
            # the admin gets the tracebacks. The watchdog will also alert.
            names = ", ".join(label for label, _, _ in failures.values())
            print(f"PARTIAL RUN: {len(failures)} of {len(SOURCE_LABELS)} "
                  f"source(s) failed ({names}) — heartbeat NOT written.")
            send_error_email(
                config,
                f"PARTIAL RUN: {len(failures)} of {len(SOURCE_LABELS)} source(s) "
                f"failed ({names}). The report email was still sent for the "
                f"other sources, with the failed ones marked.\n\n{failure_report}")
            sys.exit(1)

        HEARTBEAT_FILE.write_text(today.isoformat())
    except Exception as exc:
        print(f"ERROR: {exc}")
        send_error_email(config, f"{exc}\n\n{traceback.format_exc()}")
        sys.exit(1)


def main():
    args = sys.argv[1:]
    config = load_config()
    if "--watchdog" in args:
        run_watchdog(config)
    else:
        run_scanner(config, force="--force" in args)


if __name__ == "__main__":
    main()
