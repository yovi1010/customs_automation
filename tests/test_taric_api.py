import asyncio
import pytest
from customs_assistant.valuation.duty_service import TaricDutyService

@pytest.mark.asyncio
async def test_live_taric():
    service = TaricDutyService()
    
    # Test cases: (TARIC Code, Country, Expected hint)
    test_cases = [
        ("0202309000", "CN", "Frozen Beef from China (High Rate)"),
        ("8471300000", "US", "Laptops from US (Usually 0%)"),
        ("6109100010", "BD", "T-shirts from Bangladesh")
    ]
    
    print("📡 Testing TARIC SOAP API Integration...\n")
    
    for code, country, label in test_cases:
        print(f"🔍 Checking: {label}")
        print(f"   Code: {code}, Country: {country}")
        
        rate = await service.get_duty_rate(code, country)
        
        if rate is not None:
            print(f"   ✅ Success! Found Rate: {rate}%")
        else:
            print(f"   ❌ Failed to fetch or parse rate.")
        print("-" * 30)

if __name__ == "__main__":
    asyncio.run(test_live_taric())
