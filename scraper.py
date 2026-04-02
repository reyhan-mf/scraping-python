from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from bs4 import BeautifulSoup

URL = "https://glints.com/id/job-category/computer-software?page=2"

# Setup Chrome driver
options = webdriver.ChromeOptions()
# options.add_argument("--headless")  # Disabled - browser will open visually
options.add_argument("--no-sandbox")
options.add_argument("--disable-dev-shm-usage")
options.add_argument("user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

driver = webdriver.Chrome(options=options)

try:
    driver.get(URL)

    WebDriverWait(driver, 15).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, "div[class*='CompactJobCardListsc__JobCardListContainer']"))
    )

    soup = BeautifulSoup(driver.page_source, "html.parser")

    container = soup.find(
        "div", class_=lambda c: c and "CompactJobCardListsc__JobCardListContainer" in c
    )

    job_cards = soup.find_all(
        "div", class_=lambda c: c and "JobCardsc__JobcardContainer" in c
    )

    print(f"Container found: {'Yes' if container else 'No'}")
    print(f"Total job cards found: {len(job_cards)}")

    if container:
        print(f"Expected count (data attribute): {container.get('data-job-search-length')}")

    for i, card in enumerate(job_cards, start=1):
        article = card.find("div", role="article")
        if article:
            aria_label = article.get("aria-label", "No label")
            parts = aria_label.split(", ")
            job      = parts[0].replace("Job: ", "").strip() if len(parts) > 0 else "N/A"
            company  = parts[1].replace("Company: ", "").strip() if len(parts) > 1 else "N/A"
            location = parts[2].replace("Location: ", "").strip() if len(parts) > 2 else "N/A"

            print(f"[{i}] Job      : {job}")
            print(f"     Company  : {company}")
            print(f"     Location : {location}")
            print("------------------------------")

finally:
    driver.quit()