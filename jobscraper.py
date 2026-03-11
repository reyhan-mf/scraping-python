"""
JobStreet Fast Scraper
──────────────────────
Phase 1: Selenium collects all job card info + job IDs from listing pages (fast, no clicking).
Phase 2: requests + ThreadPoolExecutor fetches job descriptions in parallel via direct URLs.

This is ~5-10x faster than clicking each card sequentially.
"""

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



BASE_URL = "https://id.jobstreet.com/id/jobs-in-information-communication-technology"
START_PAGE = 1
MAX_PAGES = 106  
OUTPUT_CSV = "jobstreet_jobs.csv"
WAIT_TIMEOUT = 10  
MAX_WORKERS = 8  
REQUEST_TIMEOUT = 15  

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
}




def fetch_job_desc(job):
    """
    Fetch the full job description by loading the job detail page directly
    with requests (no Selenium needed). This is fast and can run in parallel.
    """
    job_id = job.get("job_id", "")
    if not job_id or job_id == "N/A":
        job["job_desc"] = "N/A (no job ID)"
        return job

    detail_url = f"https://id.jobstreet.com/id/job/{job_id}"
    try:
        resp = requests.get(detail_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")

        
        desc = extract_desc_from_json_ld(soup)
        if desc:
            job["job_desc"] = desc
            return job

        
        detail_div = soup.find("div", {"data-automation": "jobAdDetails"})
        if detail_div:
            job["job_desc"] = parse_detail_html(detail_div)
            return job

        
        desc = extract_desc_from_next_data(soup)
        if desc:
            job["job_desc"] = desc
            return job

        job["job_desc"] = "N/A (description not found in page)"
    except requests.RequestException as e:
        job["job_desc"] = f"N/A (request error: {e})"
    except Exception as e:
        job["job_desc"] = f"N/A (parse error: {e})"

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


def extract_desc_from_next_data(soup):
    """Extract description from Next.js __NEXT_DATA__ JSON blob."""
    script = soup.find("script", id="__NEXT_DATA__")
    if not script or not script.string:
        return None
    try:
        data = json.loads(script.string)
        
        
        props = data.get("props", {}).get("pageProps", {})
        job_detail = props.get("jobDetail", {}) or props.get("job", {})
        desc_html = (
            job_detail.get("jobAdDetails", {}).get("html", "")
            or job_detail.get("description", "")
        )
        if desc_html:
            desc_soup = BeautifulSoup(desc_html, "html.parser")
            return parse_detail_html(desc_soup)
    except (json.JSONDecodeError, TypeError, AttributeError):
        pass
    return None


def parse_detail_html(soup):
    """Parse a description HTML fragment into clean structured text."""
    lines = []
    for element in soup.find_all(["h2", "h3", "p", "li"]):
        text = element.get_text(strip=True)
        if text:
            if element.name in ("h2", "h3"):
                lines.append(f"\n[{text}]")
            elif element.name == "li":
                lines.append(f"  - {text}")
            else:
                lines.append(text)
    result = "\n".join(lines).strip()
    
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
                print(f"  [{completed}/{total}] ✗ {job['title'][:40]} — {desc[:50]}")

    return jobs




def create_driver():
    """Create a Chrome webdriver with sensible options."""
    options = webdriver.ChromeOptions()
    options.add_argument("--start-maximized")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--disable-images")  
    options.add_argument(
        f"user-agent={HEADERS['User-Agent']}"
    )
    
    
    driver = webdriver.Chrome(options=options)
    return driver


def extract_card_info(card):
    """Extract basic info from a job card element using data-automation attributes."""
    info = {}

    info["title"] = card.get_attribute("aria-label") or "N/A"
    info["job_id"] = card.get_attribute("data-job-id") or "N/A"

    try:
        company_el = card.find_element(By.CSS_SELECTOR, "a[data-automation='jobCompany']")
        info["company"] = company_el.text.strip()
    except NoSuchElementException:
        info["company"] = "N/A"

    try:
        location_els = card.find_elements(By.CSS_SELECTOR, "a[data-automation='jobLocation']")
        info["location"] = ", ".join(el.text.strip() for el in location_els if el.text.strip())
    except NoSuchElementException:
        info["location"] = "N/A"

    try:
        desc_el = card.find_element(By.CSS_SELECTOR, "span[data-automation='jobShortDescription']")
        info["short_desc"] = desc_el.text.strip()
    except NoSuchElementException:
        info["short_desc"] = "N/A"

    try:
        date_el = card.find_element(By.CSS_SELECTOR, "span[data-automation='jobListingDate']")
        info["posted"] = date_el.text.strip()
    except NoSuchElementException:
        info["posted"] = "N/A"

    try:
        salary_el = card.find_element(By.CSS_SELECTOR, "span[data-automation='jobSalary']")
        info["salary"] = salary_el.text.strip()
    except NoSuchElementException:
        info["salary"] = "N/A"

    try:
        link_el = card.find_element(By.CSS_SELECTOR, "a[data-automation='job-list-view-job-link']")
        href = link_el.get_attribute("href") or ""
        info["link"] = href if href.startswith("http") else f"https://id.jobstreet.com{href}"
    except NoSuchElementException:
        info["link"] = f"https://id.jobstreet.com/id/job/{info['job_id']}"

    return info


def collect_cards_from_page(driver, wait, page_num):
    url = f"{BASE_URL}?page={page_num}"
    print(f"\n{'='*60}")
    print(f"[Phase 1] Loading page {page_num}: {url}")
    print(f"{'='*60}")
    driver.get(url)

    
    try:
        wait.until(
            EC.presence_of_all_elements_located(
                (By.CSS_SELECTOR, "article[data-testid='job-card']")
            )
        )
    except TimeoutException:
        print(f"  ⚠ No job cards found on page {page_num}")
        return []

    cards = driver.find_elements(By.CSS_SELECTOR, "article[data-testid='job-card']")
    print(f"  Found {len(cards)} job cards — extracting info...")

    jobs = []
    for idx, card in enumerate(cards):
        try:
            info = extract_card_info(card)
            jobs.append(info)
            print(f"    [{idx+1}/{len(cards)}] {info['title']} @ {info['company']}")
        except StaleElementReferenceException:
            print(f"    ⚠ Card {idx+1} stale, skipping")
        except Exception as e:
            print(f"    ⚠ Card {idx+1} error: {e}")

    return jobs




def save_to_csv(jobs, filename):
    """Save list of job dicts to CSV."""
    if not jobs:
        print("No jobs to save.")
        return

    fieldnames = ["title", "company", "location", "salary", "posted",
                  "short_desc", "job_desc", "job_id", "link"]
    with open(filename, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for job in jobs:
            
            for field in fieldnames:
                job.setdefault(field, "N/A")
            writer.writerow(job)

    print(f"\n✅ Saved {len(jobs)} jobs to {filename}")


def main():
    start_time = time.time()

    
    print("🚀 PHASE 1: Collecting job cards from listing pages...\n")
    driver = create_driver()
    wait = WebDriverWait(
        driver, WAIT_TIMEOUT,
        ignored_exceptions=[StaleElementReferenceException],
    )

    all_jobs = []
    try:
        page = START_PAGE
        while page < START_PAGE + MAX_PAGES:
            page_jobs = collect_cards_from_page(driver, wait, page)
            if not page_jobs:
                print(f"\n  ⛔ Page {page} returned 0 jobs — reached the end.")
                break
            all_jobs.extend(page_jobs)
            print(f"  → Page {page} done: {len(page_jobs)} jobs (total so far: {len(all_jobs)})")
            page += 1
    except KeyboardInterrupt:
        print("\n⚠ Interrupted during Phase 1")
    finally:
        driver.quit()

    phase1_time = time.time() - start_time
    print(f"\n✅ Phase 1 complete: {len(all_jobs)} jobs in {phase1_time:.1f}s")

    if not all_jobs:
        print("No jobs found. Exiting.")
        return

    
    print("\n🚀 PHASE 2: Fetching job descriptions in parallel...\n")
    phase2_start = time.time()

    try:
        all_jobs = fetch_descriptions_parallel(all_jobs)
    except Exception as e:
        print(f"\n⚠ Phase 2 error: {e}")
    finally:
        phase2_time = time.time() - phase2_start
        total_time = time.time() - start_time

        
        success = sum(1 for j in all_jobs if not j.get("job_desc", "").startswith("N/A"))
        print(f"\n✅ Phase 2 complete: {success}/{len(all_jobs)} descriptions fetched in {phase2_time:.1f}s")

        save_to_csv(all_jobs, OUTPUT_CSV)
        print(f"\n⏱ Total time: {total_time:.1f}s ({len(all_jobs)} jobs)")


if __name__ == "__main__":
    main()
