# CRE Distress Radar

Nationwide tracker for large commercial real estate (CRE) foreclosures, special servicing transfers, appraisal haircuts, receiverships, and UCC/mezzanine defaults (≥ \$10M loans).

Completely standalone from any local residential foreclosure project—designed to run **automatically every day on GitHub Actions** and publish a static interactive HTML dashboard + map on **GitHub Pages** (`docs/`).

## Data Sources (Zero API Keys Required)
1. **SEC EDGAR `Form ABS-EE` (CMBS Loan-Level XML):** Automatically scans SEC EDGAR's daily index + real-time Atom feed for CMBS Mortgage Trust `EX-102` XML exhibits, extracting properties with `≥ $10M` loans that are in Foreclosure, REO, Bankruptcy, 30–120+ Days Delinquent, Matured Default, Special Servicing, Appraisal Reduction, or Sub-1.0x DSCR Watchlist.
2. **CRE Distress News Wire (RSS):** Aggregates Bing News RSS + Commercial Observer + TreppTalk + ConnectCRE feeds for balance-sheet bank defaults, receiverships, UCC mezzanine foreclosures, and landmark tower distress.

## Dashboard Features
- **New Changes Tab:** Daily diff engine comparing today's snapshot against previous days (`New Properties`, `Status Escalations`, `Valuation Cuts`, `Special Servicing Transfers`, and `New Headlines`).
- **Interactive US Map (Leaflet.js):** Circle markers sized by loan balance and color-coded by distress severity, with filters for property type, stage, minimum loan size, and news wire pins.
- **All Properties Table + Detail Drawer:** Sortable/searchable table with loan stack, appraisal haircut %, DSCR/occupancy, largest tenant, CMBS trust(s), direct SEC EDGAR filing links, and a browser-saved **★ Watchlist**.
- **Distress Wire Tab:** Searchable, stage-filtered CRE foreclosure and receivership news feed.

## Run Locally
```bash
# Refresh data locally (zero third-party pip installs needed — Python 3.12 stdlib only)
python3 scripts/update_data.py --max-trusts 30 --no-nominatim

# Preview the dashboard locally
python3 -m http.server 8090 --directory docs
# Open http://localhost:8090
```

## Deploy to GitHub Pages (Auto-Updates Daily)
1. Create a new GitHub repository (e.g. `cre-distress-tracker`) and push this folder:
   ```bash
   git remote add origin https://github.com/jlk610git/cre-distress-tracker.git
   git push -u origin main
   ```
2. In GitHub: **Settings → Pages → Build and deployment**:
   - Source: **Deploy from a branch**
   - Branch: `main` / folder: `/docs`
   - Click **Save**
3. In GitHub: **Settings → Actions → General → Workflow permissions**:
   - Ensure **Read and write permissions** is enabled so the daily workflow can commit updated `docs/data/*.json` files.
4. Your live site will be at `https://jlk610git.github.io/cre-distress-tracker/` and will update automatically every morning at 12:00 UTC (or anytime via **Actions → Daily CRE Distress Update → Run workflow**).
