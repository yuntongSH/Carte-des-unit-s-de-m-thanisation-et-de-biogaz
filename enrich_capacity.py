"""
Enrich CSV with capacity data + type_installation from sinoe.org.
Reads the enriched CSV (which already has commune+puissance from enrich_v2).
Fetches main page for type_installation + CAPACITE tab for capacity data.
Uses BeautifulSoup for reliable HTML parsing.
"""
import csv
import re
import time
import requests
from bs4 import BeautifulSoup

INPUT_FILE = "ademe_methanisation_sites_enriched.csv"
OUTPUT_FILE = "ademe_methanisation_sites_final.csv"

session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
})


def clean_text(text):
    if not text:
        return ""
    return text.replace("\u00a0", " ").strip()


def clean_number(text):
    if not text:
        return ""
    text = text.strip().replace(" ", "").replace("\u00a0", "")
    text = re.sub(r'[^\d,.]', '', text)
    return text


def scrape_service(service_id, timeout=15):
    """Scrape main page + CAPACITE tab for a sinoe.org service."""
    result = {}
    base_url = f"http://www.sinoe.org/fiche_service/index/id/{service_id}/simp/1"

    # Clear cookies to avoid session state pollution from previous AJAX tab requests
    session.cookies.clear()

    try:
        # === Main page ===
        resp = session.get(base_url, timeout=timeout)
        if resp.status_code != 200:
            return result
        text = resp.text

        # Type d'installation (e.g., "A la ferme", "Industriel", "Territorial")
        m = re.search(r"Type d.installation[^:]*:\s*([^<]+)", text, re.IGNORECASE)
        if m:
            val = clean_text(m.group(1))
            if val and len(val) > 1:
                result["type_installation"] = val

        # Puissance électrique installée (kWe)
        m = re.search(r'Puissance[^<]*\(kWe\)\s*:\s*([\d\s,.]+)', text, re.IGNORECASE)
        if m:
            result["puissance_kwe"] = clean_number(m.group(1))

        # Nombre d'unités from main page
        m = re.search(r"Nombre d.unit[^:]*:\s*(\d+)", text, re.IGNORECASE)
        if m:
            result["nb_unites"] = m.group(1)

        # === CAPACITE tab (AJAX) ===
        cap_url = f"http://www.sinoe.org/fiche_service/index/id/{service_id}/simp/1/onglet/CAPACITE"
        try:
            resp2 = session.get(cap_url, timeout=timeout)
            if resp2.status_code == 200:
                soup = BeautifulSoup(resp2.text, "html.parser")

                # Find all table rows - labels are in <th>, values in <td>
                for tr in soup.find_all("tr"):
                    th = tr.find("th")
                    td = tr.find("td")
                    if not th or not td:
                        continue

                    label = th.get_text(strip=True).lower()
                    value = td.get_text(strip=True)

                    if not value:
                        continue

                    if "nominale du service" in label and "tonnes" in label:
                        result["capacite_nominale_tonnes_an"] = clean_number(value)
                    elif "glementaire du service" in label and "tonnes" in label:
                        result["capacite_reglementaire_tonnes_an"] = clean_number(value)

                # Also check for nb_unites in CAPACITE tab
                text2 = resp2.text
                m = re.search(r"Nombre d.unit[^:]*:\s*(\d+)", text2, re.IGNORECASE)
                if m and "nb_unites" not in result:
                    result["nb_unites"] = m.group(1)

        except Exception:
            pass

    except requests.exceptions.Timeout:
        pass
    except Exception:
        pass

    return result


def main():
    # Read CSV
    print("Reading CSV...")
    rows = []
    with open(INPUT_FILE, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)
    print(f"Read {len(rows)} rows")

    # Collect unique service IDs
    service_ids = {}
    for row in rows:
        sid = row.get("service_id", "")
        if sid:
            service_ids[sid] = True
    print(f"Unique service IDs: {len(service_ids)}")

    # Test on one page first
    print("\nTesting on service 110423...")
    test = scrape_service("110423")
    print(f"  Result: {test}")

    # Scrape all
    print(f"\nScraping {len(service_ids)} sinoe.org pages (main + CAPACITE)...")
    enriched = {}
    done = 0

    for sid in service_ids:
        result = scrape_service(sid)
        if result:
            enriched[sid] = result
        done += 1
        if done % 50 == 0:
            print(f"  {done}/{len(service_ids)} done, {len(enriched)} enriched")
        time.sleep(0.3)

    print(f"  Total: {len(enriched)} enriched out of {len(service_ids)}")

    # Apply enriched data
    for row in rows:
        sid = row.get("service_id", "")
        if sid in enriched:
            extra = enriched[sid]
            for key in ["type_installation", "nb_unites",
                        "capacite_nominale_tonnes_an", "capacite_reglementaire_tonnes_an"]:
                if extra.get(key) and not row.get(key):
                    row[key] = extra[key]
            # Puissance: prefer sinoe value if available
            if extra.get("puissance_kwe"):
                row["puissance"] = extra["puissance_kwe"]

    # Write final CSV
    fieldnames = [
        "service_id", "nom", "departement", "commune",
        "latitude", "longitude",
        "type_installation", "type_valorisation",
        "puissance", "nb_unites",
        "capacite_nominale_tonnes_an", "capacite_reglementaire_tonnes_an",
        "url_fiche"
    ]

    with open(OUTPUT_FILE, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in sorted(rows, key=lambda r: (r.get("departement", ""), r.get("nom", ""))):
            writer.writerow(row)

    print(f"\nFinal CSV: {OUTPUT_FILE}")

    # Summary
    filled = {k: 0 for k in fieldnames}
    for row in rows:
        for k in fieldnames:
            if row.get(k):
                filled[k] += 1
    print("\nField coverage:")
    for k in fieldnames:
        pct = filled[k] / len(rows) * 100
        print(f"  {k:40s}: {filled[k]:5d} / {len(rows)} ({pct:.1f}%)")


if __name__ == "__main__":
    main()
