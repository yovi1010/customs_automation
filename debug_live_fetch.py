import requests
import datetime
from customs_assistant.core.config import get_ecb_config

def debug_live_fetch():
    config = get_ecb_config()
    currency = "CAD"
    date = datetime.date(2023, 9, 20)
    
    # Logic from _fetch_from_ecb
    start_date = date - datetime.timedelta(days=30)
    url = config.api_url.format(currency=currency)
    params = {
        "startPeriod": start_date.isoformat(),
        "endPeriod": date.isoformat()
    }
    
    print(f"URL: {url}")
    print(f"Params: {params}")
    
    try:
        response = requests.get(url, params=params, timeout=10)
        print(f"Status Code: {response.status_code}")
        print(f"Content Length: {len(response.text)}")
        if "OBS_VALUE" in response.text:
            print("FOUND 'OBS_VALUE' in response!")
            # Print a snippet around the first OBS_VALUE
            idx = response.text.find("OBS_VALUE")
            print(f"Snippet: {response.text[idx:idx+200]}")
        else:
            print("NO 'OBS_VALUE' found in response.")
            print(f"First 1000 chars: {response.text[:1000]}")
    except Exception as e:
        print(f"Request failed: {e}")

if __name__ == "__main__":
    debug_live_fetch()
