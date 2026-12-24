from playwright.sync_api import sync_playwright, Error as PlaywrightError
import json
from pathlib import Path
def save_to_file(page):
    with open("extraction.txt", 'a') as f:
        f.write(json.dumps(page.evaluate(script)))
        f.write(f'\n')

js_script = Path(__file__).parent / "page_repr.js"
script = js_script.read_text()

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    page = browser.new_page()
    page.goto("https://www.youtube.com", wait_until="domcontentloaded")
    save_to_file(page)
    page.goto("https://playwright.dev/python/docs/library", wait_until="domcontentloaded")
    save_to_file(page)
    page.goto("https://portal.azure.com/#view/Microsoft_Azure_GTM/Billing.MenuView/~/overview/scopeId/%2Fproviders%2FMicrosoft.Billing%2FbillingAccounts%2Fbf4ae7d9-6131-5c4d-8202-eb3bfb50e4b5%3Ac4f1b323-2bcb-47ba-b13b-701d8683ae0c_2019-05-31/scope/BillingAccount", wait_until="domcontentloaded")
    save_to_file(page)

    
