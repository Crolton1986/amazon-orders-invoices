"""Amazon URLs. Everything tied to Amazon's site structure lives here or in amazon_api.py."""

BASE_URL = "https://www.amazon.com"
INVOICES_URL = f"{BASE_URL}/b2b/invoices"
ORDER_HISTORY_URL = f"{BASE_URL}/gp/css/order-history"
DOWNLOAD_HISTORY_URL = f"{BASE_URL}/b2b/invoices/download/history"


def is_signin_url(url: str) -> bool:
    return "signin" in url.split("?")[0] or "/ap/" in url.split("?")[0]
