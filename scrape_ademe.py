"""
Scrape all methanisation sites from the ADEME SINOE map.
Uses UTFGrid tiles at unit-level zoom to extract all features.
Then scrapes sinoe.org for full details.
"""
import json
import base64
import time
import csv
import re
from urllib.parse import urlencode
from playwright.sync_api import sync_playwright
from pyproj import Transformer

# Constants
URL = "https://eci-sig.ademe.fr/adws/app/bb11ce07-5cc9-11eb-a8fe-7dd6c4f9bb1d/index.html"
BASE = "https://eci-sig.ademe.fr/adws/app/bb11ce07-5cc9-11eb-a8fe-7dd6c4f9bb1d/services/aas/v1"

# France bounding box in EPSG:3857 (from the search extent result)
FRANCE_MINX = -572072.79
FRANCE_MINY = 5065996.45
FRANCE_MAXX = 1064194.67
FRANCE_MAXY = 6637051.98

# Analysis/layer IDs
LAYER_UNIT_LIST = "c21303ac-5cc9-11eb-a8fe-7dd6c4f9bb1d"  # Liste des unités de méthanisation
LAYER_UNIT_TYPE = "c21a2fa6-5cc9-11eb-a8fe-7dd6c4f9bb1d"  # par type de valorisation
LAYER_DEPT = "c227eb55-5cc9-11eb-a8fe-7dd6c4f9bb1d"  # departments
LAYER_REGION_COUNT = "c2023bb9-5cc9-11eb-a8fe-7dd6c4f9bb1d"  # region count

# Map ID
MAP_ID = "c2221eef-5cc9-11eb-a8fe-7dd6c4f9bb1d"
# Map entries (layers)
MAP_ENTRIES = "98623732-5993-11eb-8b45-c35bd5535ebc,87477ae5-5690-11eb-8ce1-1171a78acfa7"

# Transformer for coordinate conversion
transformer = Transformer.from_crs("EPSG:3857", "EPSG:4326", always_xy=True)


def decode_utf8_base64(b64_str):
    """Decode base64-encoded UTF-8 string."""
    try:
        return base64.b64decode(b64_str).decode("utf-8")
    except Exception:
        return b64_str


def parse_utfgrid_feature(raw_data, layer_id_filter=None):
    """Parse a UTFGrid feature data string.
    Format: layer_id,feature_id,base64_tooltip,base64_url,other1,other2,...
    """
    parts = raw_data.split(",", 6)
    if len(parts) < 4:
        return None

    layer_id = parts[0]
    if layer_id_filter and layer_id not in layer_id_filter:
        return None

    feature_id = parts[1]
    tooltip_b64 = parts[2]
    url_b64 = parts[3]

    tooltip = decode_utf8_base64(tooltip_b64) if tooltip_b64 else ""
    url = decode_utf8_base64(url_b64) if url_b64 else ""

    return {
        "layer_id": layer_id,
        "feature_id": feature_id,
        "tooltip": tooltip,
        "url": url
    }


def parse_tooltip_list(tooltip):
    """Parse tooltip from 'Liste des unités de méthanisation' analysis."""
    data = {}
    for line in tooltip.split("\n"):
        if " : " in line:
            key, val = line.split(" : ", 1)
            key = key.strip()
            val = val.strip()
            data[key] = val
    return data


def get_utfgrid_tile(page, oc_id, minx, miny, maxx, maxy, width=512, height=512):
    """Fetch UTFGrid tile for a given extent."""
    data = {
        "entries": MAP_ENTRIES,
        "subs": ",",
        "id": MAP_ID,
        "locale": "fr_FR",
        "mergeOverlayContextLayers": "true",
        "renderOverlayContexts": oc_id,
        "minx": str(minx),
        "miny": str(miny),
        "maxx": str(maxx),
        "maxy": str(maxy),
        "srs": "EPSG:3857",
        "width": str(width),
        "height": str(height),
        "dummy": str(int(time.time() * 1000))
    }

    resp = page.evaluate("""(data) => {
        return fetch('%s/maps/getUtfGridTile', {
            method: 'POST',
            headers: {'Content-Type': 'application/x-www-form-urlencoded'},
            body: data
        }).then(r => r.text())
    }""" % BASE, urlencode(data))

    return resp


def extract_features_from_utfgrid(utfgrid_json, minx, miny, maxx, maxy, width, height):
    """Extract features from UTFGrid JSON response."""
    features = {}
    try:
        data = json.loads(utfgrid_json)
        for layer_key, layer_val in data.get("results", {}).items():
            grid_data = json.loads(layer_val)
            keys = grid_data.get("keys", [])
            feature_data = grid_data.get("data", {})
            grid = grid_data.get("grid", [])

            for fkey, fval in feature_data.items():
                parsed = parse_utfgrid_feature(fval, {LAYER_UNIT_LIST, LAYER_UNIT_TYPE})
                if parsed:
                    fid = f"{parsed['layer_id']}_{parsed['feature_id']}"
                    if fid not in features:
                        features[fid] = parsed

                        # Try to find the grid position for approximate coordinates
                        # Find the key index for this feature
                        key_char = fkey
                        # Search grid for this character to get position
                        for row_idx, row in enumerate(grid):
                            col_idx = row.find(key_char)
                            if col_idx >= 0:
                                # Calculate approximate coordinates
                                x = minx + (col_idx / len(row)) * (maxx - minx)
                                y = maxy - (row_idx / len(grid)) * (maxy - miny)
                                parsed["approx_x"] = x
                                parsed["approx_y"] = y
                                break
    except Exception as e:
        pass

    return features


def main():
    all_features = {}  # keyed by feature_id to dedup

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )
        page = context.new_page()

        print("Loading page...")
        page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(12000)
        print("Page loaded.")

        # Create overlay context
        oc_resp = page.evaluate("""() => {
            return fetch('%s/overlayContexts/create?dummy=' + Date.now(), {
                method: 'POST',
                headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                body: 'lifeTime=SESSION'
            }).then(r => r.json())
        }""" % BASE)
        oc_id = oc_resp["id"]
        print(f"Overlay context: {oc_id}")

        # Configure overlay with both unit layers
        config_body = json.dumps([
            {
                "name": "unit_list",
                "title": "Liste des unités de méthanisation",
                "functionsIds": [LAYER_UNIT_LIST],
                "filterContext": {
                    "filterInputs": [],
                    "featureSelectionFilter": {"features": [], "selectionCrs": "EPSG:3857"}
                },
                "printLegendVisibility": "IF_TRIGGERED",
                "customizationAdapters": [],
                "resolveConflicts": True,
                "operation": "REPLACE_LAYER_BY_NAME"
            },
            {
                "name": "unit_type",
                "title": "Liste des unités par type de valorisation",
                "functionsIds": [LAYER_UNIT_TYPE],
                "filterContext": {
                    "filterInputs": [],
                    "featureSelectionFilter": {"features": [], "selectionCrs": "EPSG:3857"}
                },
                "printLegendVisibility": "IF_TRIGGERED",
                "customizationAdapters": [],
                "resolveConflicts": True,
                "operation": "REPLACE_LAYER_BY_NAME"
            }
        ])

        config_resp = page.evaluate("""(data) => {
            return fetch('%s/overlayContexts/%s?dummy=' + Date.now(), {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: data
            }).then(r => r.text())
        }""" % (BASE, oc_id), config_body)
        print("Overlay context configured.")

        # Tile across France
        # Use tiles of ~100km x 60km (roughly the extent that shows features well)
        tile_width_m = 100000  # 100km
        tile_height_m = 60000  # 60km (approx)

        x_start = FRANCE_MINX
        x_end = FRANCE_MAXX
        y_start = FRANCE_MINY
        y_end = FRANCE_MAXY

        n_cols = int((x_end - x_start) / tile_width_m) + 1
        n_rows = int((y_end - y_start) / tile_height_m) + 1

        total_tiles = n_cols * n_rows
        print(f"Tiling France: {n_cols} cols x {n_rows} rows = {total_tiles} tiles")

        tile_count = 0
        for row in range(n_rows):
            for col in range(n_cols):
                minx = x_start + col * tile_width_m
                miny = y_start + row * tile_height_m
                maxx = minx + tile_width_m
                maxy = miny + tile_height_m

                tile_count += 1

                utfgrid_json = get_utfgrid_tile(page, oc_id, minx, miny, maxx, maxy)
                features = extract_features_from_utfgrid(utfgrid_json, minx, miny, maxx, maxy, 512, 512)

                new_count = 0
                for fid, fdata in features.items():
                    if fid not in all_features:
                        all_features[fid] = fdata
                        new_count += 1

                if new_count > 0:
                    print(f"  Tile {tile_count}/{total_tiles}: +{new_count} new features (total: {len(all_features)})")

                # Small delay
                if tile_count % 10 == 0:
                    time.sleep(0.5)

        print(f"\nTotal unique features: {len(all_features)}")

        # Now let's also scrape the sinoe.org URLs for detailed data
        print("\nScraping sinoe.org for detailed data...")

        # Collect unique sinoe.org URLs
        sinoe_urls = {}
        for fid, fdata in all_features.items():
            url = fdata.get("url", "")
            if "sinoe.org" in url:
                # Extract service ID
                m = re.search(r'/id/(\d+)', url)
                if m:
                    sid = m.group(1)
                    sinoe_urls[sid] = {"url": url, "feature_data": fdata}

        print(f"Unique sinoe.org service IDs: {len(sinoe_urls)}")

        # Scrape each sinoe.org page
        detailed_data = {}
        for i, (sid, sdata) in enumerate(sinoe_urls.items()):
            url = sdata["url"]
            if not url.startswith("http"):
                continue

            try:
                resp = page.evaluate("""(url) => {
                    return fetch(url).then(r => r.text()).catch(e => 'ERROR: ' + e.message);
                }""", url)

                if resp and not resp.startswith("ERROR"):
                    detailed_data[sid] = resp
                    if (i + 1) % 50 == 0:
                        print(f"  Scraped {i + 1}/{len(sinoe_urls)} pages")
                else:
                    print(f"  Error scraping {url}: {resp[:100] if resp else 'empty'}")
            except Exception as e:
                print(f"  Error scraping {url}: {e}")

            time.sleep(0.3)

        print(f"Successfully scraped {len(detailed_data)} pages")

        browser.close()

    # Process and build CSV
    print("\nBuilding CSV...")

    rows = []
    for fid, fdata in all_features.items():
        tooltip = fdata.get("tooltip", "")
        parsed = parse_tooltip_list(tooltip)
        url = fdata.get("url", "")

        # Get coordinates
        approx_x = fdata.get("approx_x")
        approx_y = fdata.get("approx_y")
        lat, lon = None, None
        if approx_x and approx_y:
            lon, lat = transformer.transform(approx_x, approx_y)

        # Extract service ID
        service_id = ""
        m = re.search(r'/id/(\d+)', url)
        if m:
            service_id = m.group(1)

        # Determine type info
        layer_id = fdata.get("layer_id", "")
        nom = parsed.get("Nom", "")
        departement = parsed.get("Département", "")
        puissance = parsed.get("Puissance", "")
        type_installation = parsed.get("Type installation", "")
        type_valorisation = parsed.get("Type de valorisation", "")

        # Parse sinoe.org page for additional details
        html = detailed_data.get(service_id, "")
        nb_unites = ""
        capacite_nominale = ""
        capacite_reglementaire = ""
        commune = ""

        if html:
            # Extract data from HTML
            for pattern, field_name in [
                (r'Nombre\s+d.unit[ée]s?\s*(?:de m[ée]thanisation)?\s*[:=]\s*(\d+)', 'nb_unites'),
                (r'Capacit[ée]\s+nominale\s+du\s+service\s*\(tonnes/an\)\s*[:=]\s*([\d\s,.]+)', 'cap_nom'),
                (r'Capacit[ée]\s+r[ée]glementaire\s+du\s+service\s*\(tonnes/an\)\s*[:=]\s*([\d\s,.]+)', 'cap_regl'),
                (r'Commune\s*[:=]\s*([^<\n]+)', 'commune'),
                (r'commune.*?<.*?>(.*?)<', 'commune2'),
            ]:
                m = re.search(pattern, html, re.IGNORECASE)
                if m:
                    val = m.group(1).strip()
                    if field_name == 'nb_unites': nb_unites = val
                    elif field_name == 'cap_nom': capacite_nominale = val
                    elif field_name == 'cap_regl': capacite_reglementaire = val
                    elif field_name in ('commune', 'commune2') and not commune: commune = val

        row = {
            "service_id": service_id,
            "nom": nom,
            "departement": departement,
            "commune": commune,
            "latitude": f"{lat:.6f}" if lat else "",
            "longitude": f"{lon:.6f}" if lon else "",
            "type_installation": type_installation,
            "type_valorisation": type_valorisation,
            "puissance": puissance,
            "nb_unites": nb_unites,
            "capacite_nominale_tonnes_an": capacite_nominale,
            "capacite_reglementaire_tonnes_an": capacite_reglementaire,
            "url_fiche": url,
            "layer": "list" if layer_id == LAYER_UNIT_LIST else "valorisation"
        }
        rows.append(row)

    # Deduplicate by service_id (merge list and valorisation data)
    merged = {}
    for row in rows:
        sid = row["service_id"]
        if not sid:
            sid = row["nom"]
        if sid not in merged:
            merged[sid] = row.copy()
        else:
            # Merge: fill in empty fields from second entry
            existing = merged[sid]
            for key, val in row.items():
                if val and not existing.get(key):
                    existing[key] = val
            # Specifically merge type info
            if row["type_valorisation"] and not existing["type_valorisation"]:
                existing["type_valorisation"] = row["type_valorisation"]
            if row["type_installation"] and not existing["type_installation"]:
                existing["type_installation"] = row["type_installation"]

    # Write CSV
    output_file = "ademe_methanisation_sites.csv"
    fieldnames = [
        "service_id", "nom", "departement", "commune",
        "latitude", "longitude",
        "type_installation", "type_valorisation",
        "puissance", "nb_unites",
        "capacite_nominale_tonnes_an", "capacite_reglementaire_tonnes_an",
        "url_fiche"
    ]

    with open(output_file, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        for row in sorted(merged.values(), key=lambda r: r.get("departement", "")):
            writer.writerow(row)

    print(f"\nCSV written to {output_file} with {len(merged)} sites")


if __name__ == "__main__":
    main()
