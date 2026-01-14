
import requests
import xml.etree.ElementTree as ET
from datetime import datetime

TARIC_API_URL = "https://ec.europa.eu/taxation_customs/dds2/taric/services/goods"

def check_declarable(taric_code):
    today = datetime.now().strftime("%Y-%m-%d")
    
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:goo="http://goodsNomenclatureForWS.ws.taric.dds.s/">
   <soapenv:Header/>
   <soapenv:Body>
      <goo:goodsDescrForWs>
         <goo:goodsCode>{taric_code}</goo:goodsCode>
         <goo:languageCode>en</goo:languageCode>
         <goo:referenceDate>{today}</goo:referenceDate>
      </goo:goodsDescrForWs>
   </soapenv:Body>
</soapenv:Envelope>
"""
    headers = {
        "Content-Type": "text/xml;charset=UTF-8",
        "User-Agent": "CustomsAssistant/1.0"
    }
    
    try:
        response = requests.post(TARIC_API_URL, data=xml, headers=headers)
        response.raise_for_status()
        
        # Parse XML
        root = ET.fromstring(response.text)
        
        # Namespace map might differ, simple search
        declarable = "Unknown"
        description = "Unknown"
        
        for elem in root.iter():
            if elem.tag.endswith("declarable"):
                declarable = elem.text
            if elem.tag.endswith("description"):
                description = elem.text
                
        print(f"Code: {taric_code}")
        print(f"Declarable: {declarable}")
        print(f"Description: {description}")
        print("-" * 30)
        
    except Exception as e:
        print(f"Error checking {taric_code}: {e}")

if __name__ == "__main__":
    # Test the problematic parent code and a likely child code from the image
    check_declarable("0202309000")
    check_declarable("0202309011") # Checking a child code seen in image
