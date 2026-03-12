import csv
import time
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    TimeoutException,
    NoSuchElementException,
    StaleElementReferenceException,
)
from bs4 import BeautifulSoup


# ── Configuration ──────────────────────────────────────────────────────────────
SEARCH_KEYWORDS = "software developer"
SEARCH_LOCATION = "Indonesia"
# LinkedIn paginates by 25: start=0, start=25, start=50 …
MAX_PAGES = 3  # For testing: first 3 pages (0, 25, 50) → up to 75 jobs
OUTPUT_CSV = "linkedin_jobs.csv"
WAIT_TIMEOUT = 15
MAX_WORKERS = 6
REQUEST_TIMEOUT = 15

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,id;q=0.8",
}


def build_search_url(start=0):
    """Build the LinkedIn job search URL with pagination offset."""
    keywords = SEARCH_KEYWORDS.replace(" ", "%20")
    location = SEARCH_LOCATION.replace(" ", "%20")
    return (
        f"https://www.linkedin.com/jobs/search/"
        f"?keywords={keywords}"
        f"&location={location}"
        f"&origin=JOB_SEARCH_PAGE_SEARCH_BUTTON"
        f"&refresh=true"
        f"&start={start}"
    )


# ── Phase 1 helpers: Selenium card extraction ─────────────────────────────────

def create_driver():
    """Create a Chrome webdriver with sensible options."""
    options = webdriver.ChromeOptions()
    options.add_argument("--start-maximized")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--disable-images")
    options.add_argument(f"user-agent={HEADERS['User-Agent']}")
    # Reduce detection risk
    options.add_experimental_option("excludeSwitches", ["enable-automation"])
    options.add_experimental_option("useAutomationExtension", False)

    driver = webdriver.Chrome(options=options)
    # Stealth tweak
    driver.execute_cdp_cmd(
        "Page.addScriptToEvaluateOnNewDocument",
        {"source": "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"},
    )
    return driver


def extract_card_info(card):
    """
    Extract basic info from a LinkedIn job card element.

    Selectors based on LinkedIn's DOM:
      - data-job-id on the .job-card-container div
      - aria-label on the title <a>
      - company in .artdeco-entity-lockup__subtitle
      - location in .artdeco-entity-lockup__caption
      - posted time in .job-card-container__footer-item time
    """
    info = {}

    # ── Job ID ──
    try:
        container = card.find_element(By.CSS_SELECTOR, "div[data-job-id]")
        info["job_id"] = container.get_attribute("data-job-id") or "N/A"
    except NoSuchElementException:
        info["job_id"] = "N/A"

    # ── Title ──
    try:
        title_el = card.find_element(
            By.CSS_SELECTOR, "a.job-card-list__title--link, a.job-card-container__link"
        )
        info["title"] = title_el.get_attribute("aria-label") or title_el.text.strip()
    except NoSuchElementException:
        info["title"] = "N/A"

    # ── Company ──
    try:
        company_el = card.find_element(
            By.CSS_SELECTOR, ".artdeco-entity-lockup__subtitle span"
        )
        info["company"] = company_el.text.strip()
    except NoSuchElementException:
        info["company"] = "N/A"

    # ── Location ──
    try:
        location_el = card.find_element(
            By.CSS_SELECTOR, ".artdeco-entity-lockup__caption li span"
        )
        info["location"] = location_el.text.strip()
    except NoSuchElementException:
        info["location"] = "N/A"

    # ── Posted date ──
    try:
        time_el = card.find_element(By.CSS_SELECTOR, "time")
        info["posted"] = time_el.text.strip()
        info["posted_date"] = time_el.get_attribute("datetime") or "N/A"
    except NoSuchElementException:
        info["posted"] = "N/A"
        info["posted_date"] = "N/A"

    # ── Link ──
    try:
        link_el = card.find_element(
            By.CSS_SELECTOR, "a.job-card-list__title--link, a.job-card-container__link"
        )
        href = link_el.get_attribute("href") or ""
        if href.startswith("http"):
            info["link"] = href.split("?")[0]  # clean URL
        else:
            info["link"] = f"https://www.linkedin.com{href.split('?')[0]}"
    except NoSuchElementException:
        info["link"] = f"https://www.linkedin.com/jobs/view/{info['job_id']}/"

    return info


def scroll_job_list(driver, pause=1.0):
    """
    Scroll the job results list panel so all 25 cards are loaded
    (LinkedIn lazy-loads cards as you scroll).
    """
    try:
        results_list = driver.find_element(By.CSS_SELECTOR, ".scaffold-layout__list")
        for _ in range(5):
            driver.execute_script(
                "arguments[0].scrollTop = arguments[0].scrollHeight", results_list
            )
            time.sleep(pause)
    except Exception:
        # Fallback: scroll the whole page
        for _ in range(5):
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(pause)


def collect_cards_from_page(driver, wait, page_num):
    """Load a search results page and extract all job cards."""
    start = page_num * 25
    url = build_search_url(start)
    print(f"\n{'='*60}")
    print(f"[Phase 1] Loading page {page_num + 1} (start={start}): {url}")
    print(f"{'='*60}")

    driver.get(url)

    # Wait for cards to appear
    try:
        wait.until(
            EC.presence_of_all_elements_located(
                (By.CSS_SELECTOR, "li[data-occludable-job-id], div[data-job-id]")
            )
        )
    except TimeoutException:
        print(f"  ⚠ No job cards found on page {page_num + 1}")
        return []

    # Scroll to load all lazy-loaded cards
    scroll_job_list(driver)

    # Grab all card <li> elements
    cards = driver.find_elements(By.CSS_SELECTOR, "li[data-occludable-job-id]")
    if not cards:
        # Fallback selector
        cards = driver.find_elements(
            By.CSS_SELECTOR, ".scaffold-layout__list-item, .jobs-search-results__list-item"
        )

    print(f"  Found {len(cards)} job cards — extracting info...")

    jobs = []
    for idx, card in enumerate(cards):
        try:
            info = extract_card_info(card)
            if info["job_id"] != "N/A":
                jobs.append(info)
                print(f"    [{idx+1}/{len(cards)}] {info['title']} @ {info['company']}")
            else:
                print(f"    [{idx+1}/{len(cards)}] ⚠ Skipped (no job ID)")
        except StaleElementReferenceException:
            print(f"    ⚠ Card {idx+1} stale, skipping")
        except Exception as e:
            print(f"    ⚠ Card {idx+1} error: {e}")

    return jobs


# ── Phase 2 helpers: Parallel description fetching ────────────────────────────

def fetch_job_desc(job):
    """
    Fetch the full job description from the LinkedIn public job page.
    LinkedIn exposes public job pages at /jobs/view/<job_id>/ which can
    be fetched without authentication.
    """
    job_id = job.get("job_id", "")
    if not job_id or job_id == "N/A":
        job["job_desc"] = "N/A (no job ID)"
        return job

    detail_url = f"https://www.linkedin.com/jobs/view/{job_id}/"
    try:
        resp = requests.get(detail_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        # Strategy 1: Look for the job description div
        desc_div = soup.find("div", class_="description__text")
        if not desc_div:
            desc_div = soup.find("div", {"class": re.compile(r"show-more-less-html__markup")})
        if not desc_div:
            desc_div = soup.find("div", {"id": "job-details"})
        if not desc_div:
            desc_div = soup.find("section", class_="description")

        if desc_div:
            job["job_desc"] = parse_detail_html(desc_div)
            return job

        # Strategy 2: JSON-LD structured data
        desc = extract_desc_from_json_ld(soup)
        if desc:
            job["job_desc"] = desc
            return job

        job["job_desc"] = "N/A (description not found in page)"
    except requests.RequestException as e:
        job["job_desc"] = f"N/A (request error: {e})"
    except Exception as e:
        job["job_desc"] = f"N/A (parse error: {e})"

    return job


def fetch_job_desc_selenium(driver, job):
    """
    Fallback: fetch description using the Selenium driver by navigating
    to the job detail page directly.
    """
    job_id = job.get("job_id", "")
    if not job_id or job_id == "N/A":
        job["job_desc"] = "N/A (no job ID)"
        return job

    try:
        detail_url = f"https://www.linkedin.com/jobs/view/{job_id}/"
        driver.get(detail_url)
        time.sleep(3)

        wait = WebDriverWait(driver, WAIT_TIMEOUT)
        desc_el = wait.until(
            EC.presence_of_element_located(
                (By.CSS_SELECTOR, "#job-details, .jobs-description__content, .description__text")
            )
        )
        html = desc_el.get_attribute("innerHTML")
        soup = BeautifulSoup(html, "html.parser")
        job["job_desc"] = parse_detail_html(soup)
    except Exception as e:
        job["job_desc"] = f"N/A (selenium error: {e})"

    return job


def extract_desc_from_json_ld(soup):
    """Extract description from JSON-LD structured data if available."""
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string)
            if isinstance(data, dict) and data.get("@type") == "JobPosting":
                desc_html = data.get("description", "")
                if desc_html:
                    desc_soup = BeautifulSoup(desc_html, "html.parser")
                    return parse_detail_html(desc_soup)
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("@type") == "JobPosting":
                        desc_html = item.get("description", "")
                        if desc_html:
                            desc_soup = BeautifulSoup(desc_html, "html.parser")
                            return parse_detail_html(desc_soup)
        except (json.JSONDecodeError, TypeError):
            continue
    return None


def parse_detail_html(soup):
    """Parse a description HTML fragment into clean structured text."""
    lines = []
    for element in soup.find_all(["h1", "h2", "h3", "p", "li"]):
        text = element.get_text(strip=True)
        if text and len(text) > 2:
            if element.name in ("h1", "h2", "h3"):
                lines.append(f"\n[{text}]")
            elif element.name == "li":
                lines.append(f"  - {text}")
            else:
                lines.append(text)

    result = "\n".join(lines).strip()

    # Remove duplicate lines from nested elements
    seen = set()
    unique_lines = []
    for line in result.split("\n"):
        stripped = line.strip()
        if stripped and stripped not in seen:
            seen.add(stripped)
            unique_lines.append(line)
    result = "\n".join(unique_lines).strip()

    if not result:
        result = soup.get_text(separator="\n", strip=True)
    return result


def fetch_descriptions_parallel(jobs):
    """Fetch all job descriptions in parallel using ThreadPoolExecutor."""
    total = len(jobs)
    completed = 0
    print(f"\n⚡ Fetching {total} job descriptions in parallel ({MAX_WORKERS} threads)...")

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(fetch_job_desc, job): job for job in jobs}
        for future in as_completed(futures):
            completed += 1
            job = future.result()
            desc = job.get("job_desc", "")
            if desc and not desc.startswith("N/A"):
                print(f"  [{completed}/{total}] ✓ {job['title'][:40]} — {len(desc)} chars")
            else:
                print(f"  [{completed}/{total}] ✗ {job['title'][:40]} — {desc[:60]}")

    return jobs


def fetch_descriptions_selenium(driver, jobs):
    """
    Fallback: sequentially fetch descriptions via Selenium for jobs
    that failed with requests (e.g. if LinkedIn blocks unauthenticated requests).
    """
    failed = [j for j in jobs if j.get("job_desc", "").startswith("N/A")]
    if not failed:
        return jobs

    print(f"\n🔄 Retrying {len(failed)} failed descriptions with Selenium...")
    for idx, job in enumerate(failed):
        print(f"  [{idx+1}/{len(failed)}] {job['title'][:40]}...", end=" ")
        fetch_job_desc_selenium(driver, job)
        desc = job.get("job_desc", "")
        if desc and not desc.startswith("N/A"):
            print(f"✓ {len(desc)} chars")
        else:
            print(f"✗ {desc[:50]}")
        time.sleep(1)  # be polite

    return jobs


# ── CSV output ────────────────────────────────────────────────────────────────

def save_to_csv(jobs, filename):
    """Save list of job dicts to CSV."""
    if not jobs:
        print("No jobs to save.")
        return

    fieldnames = [
        "title", "company", "location", "posted", "posted_date",
        "job_desc", "job_id", "link",
    ]
    with open(filename, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for job in jobs:
            for field in fieldnames:
                job.setdefault(field, "N/A")
            writer.writerow(job)

    print(f"\n✅ Saved {len(jobs)} jobs to {filename}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    start_time = time.time()

    # ── Phase 1: Collect job cards with Selenium ──────────────────────────────
    print("🚀 PHASE 1: Collecting job cards from LinkedIn search pages...\n")
    print(f"   Search: '{SEARCH_KEYWORDS}' in '{SEARCH_LOCATION}'")
    print(f"   Pages to scrape: {MAX_PAGES} (up to {MAX_PAGES * 25} jobs)\n")

    driver = create_driver()
    wait = WebDriverWait(
        driver, WAIT_TIMEOUT,
        ignored_exceptions=[StaleElementReferenceException],
    )

    all_jobs = []
    seen_ids = set()  # deduplicate across pages

    try:
        for page_num in range(MAX_PAGES):
            page_jobs = collect_cards_from_page(driver, wait, page_num)
            if not page_jobs:
                print(f"\n  ⛔ Page {page_num + 1} returned 0 jobs — reached the end.")
                break

            # Deduplicate
            new_jobs = []
            for job in page_jobs:
                if job["job_id"] not in seen_ids:
                    seen_ids.add(job["job_id"])
                    new_jobs.append(job)

            all_jobs.extend(new_jobs)
            print(
                f"  → Page {page_num + 1} done: {len(new_jobs)} new jobs "
                f"(total so far: {len(all_jobs)})"
            )
            time.sleep(2)  # polite delay between pages

    except KeyboardInterrupt:
        print("\n⚠ Interrupted during Phase 1")
    finally:
        pass  # keep driver alive for possible Phase 2 fallback

    phase1_time = time.time() - start_time
    print(f"\n✅ Phase 1 complete: {len(all_jobs)} jobs in {phase1_time:.1f}s")

    if not all_jobs:
        print("No jobs found. Exiting.")
        driver.quit()
        return

    # ── Phase 2: Fetch full job descriptions ──────────────────────────────────
    print("\n🚀 PHASE 2: Fetching job descriptions...\n")
    phase2_start = time.time()

    try:
        # First try parallel requests (fast)
        all_jobs = fetch_descriptions_parallel(all_jobs)

        # Retry failures with Selenium (slower but more reliable)
        all_jobs = fetch_descriptions_selenium(driver, all_jobs)
    except Exception as e:
        print(f"\n⚠ Phase 2 error: {e}")
    finally:
        driver.quit()
        phase2_time = time.time() - phase2_start
        total_time = time.time() - start_time

        success = sum(1 for j in all_jobs if not j.get("job_desc", "").startswith("N/A"))
        print(
            f"\n✅ Phase 2 complete: {success}/{len(all_jobs)} descriptions "
            f"fetched in {phase2_time:.1f}s"
        )

        save_to_csv(all_jobs, OUTPUT_CSV)
        print(f"\n⏱ Total time: {total_time:.1f}s ({len(all_jobs)} jobs)")


if __name__ == "__main__":
    main()