"""Fast US city/state centroid geocoder with optional Nominatim cache."""

from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# Major US cities (city_lower, state_upper) -> (lat, lon)
CITY_COORDS: dict[tuple[str, str], tuple[float, float]] = {
    ("new york", "NY"): (40.7128, -74.0060),
    ("manhattan", "NY"): (40.7831, -73.9712),
    ("brooklyn", "NY"): (40.6782, -73.9442),
    ("queens", "NY"): (40.7282, -73.7949),
    ("bronx", "NY"): (40.8448, -73.8648),
    ("white plains", "NY"): (41.0340, -73.7629),
    ("buffalo", "NY"): (42.8864, -78.8784),
    ("rochester", "NY"): (43.1566, -77.6088),
    ("albany", "NY"): (42.6526, -73.7562),
    ("chicago", "IL"): (41.8781, -87.6298),
    ("evanston", "IL"): (42.0451, -87.6877),
    ("naperville", "IL"): (41.7508, -88.1535),
    ("schaumburg", "IL"): (42.0334, -88.0834),
    ("oak brook", "IL"): (41.8328, -87.9289),
    ("los angeles", "CA"): (34.0522, -118.2437),
    ("san francisco", "CA"): (37.7749, -122.4194),
    ("san diego", "CA"): (32.7157, -117.1611),
    ("san jose", "CA"): (37.3382, -121.8863),
    ("oakland", "CA"): (37.8044, -122.2712),
    ("sacramento", "CA"): (38.5816, -121.4944),
    ("irvine", "CA"): (33.6846, -117.8265),
    ("anaheim", "CA"): (33.8366, -117.9143),
    ("santa monica", "CA"): (34.0195, -118.4912),
    ("beverly hills", "CA"): (34.0736, -118.4004),
    ("pasadena", "CA"): (34.1478, -118.1445),
    ("palo alto", "CA"): (37.4419, -122.1430),
    ("sunnyvale", "CA"): (37.3688, -122.0363),
    ("santa clara", "CA"): (37.3541, -121.9552),
    ("burbank", "CA"): (34.1808, -118.3090),
    ("glendale", "CA"): (34.1425, -118.2551),
    ("long beach", "CA"): (33.7701, -118.1937),
    ("fresno", "CA"): (36.7378, -119.7871),
    ("riverside", "CA"): (33.9806, -117.3755),
    ("miami", "FL"): (25.7617, -80.1918),
    ("miami beach", "FL"): (25.7907, -80.1300),
    ("coral gables", "FL"): (25.7215, -80.2684),
    ("fort lauderdale", "FL"): (26.1224, -80.1373),
    ("boca raton", "FL"): (26.3683, -80.1289),
    ("west palm beach", "FL"): (26.7153, -80.0534),
    ("tampa", "FL"): (27.9506, -82.4572),
    ("st. petersburg", "FL"): (27.7676, -82.6403),
    ("orlando", "FL"): (28.5383, -81.3792),
    ("jacksonville", "FL"): (30.3322, -81.6557),
    ("naples", "FL"): (26.1420, -81.7948),
    ("dallas", "TX"): (32.7767, -96.7970),
    ("houston", "TX"): (29.7604, -95.3698),
    ("austin", "TX"): (30.2672, -97.7431),
    ("san antonio", "TX"): (29.4241, -98.4936),
    ("fort worth", "TX"): (32.7555, -97.3308),
    ("plano", "TX"): (33.0198, -96.6989),
    ("irving", "TX"): (32.8140, -96.9489),
    ("arlington", "TX"): (32.7357, -97.1081),
    ("frisco", "TX"): (33.1507, -96.8236),
    ("el paso", "TX"): (31.7619, -106.4850),
    ("atlanta", "GA"): (33.7490, -84.3880),
    ("alpharetta", "GA"): (34.0754, -84.2941),
    ("marietta", "GA"): (33.9526, -84.5499),
    ("savannah", "GA"): (32.0809, -81.0912),
    ("boston", "MA"): (42.3601, -71.0589),
    ("cambridge", "MA"): (42.3736, -71.1097),
    ("waltham", "MA"): (42.3765, -71.2356),
    ("philadelphia", "PA"): (39.9526, -75.1652),
    ("pittsburgh", "PA"): (40.4406, -79.9959),
    ("king of prussia", "PA"): (40.0893, -75.3960),
    ("washington", "DC"): (38.9072, -77.0369),
    ("arlington", "VA"): (38.8816, -77.0910),
    ("alexandria", "VA"): (38.8048, -77.0469),
    ("reston", "VA"): (38.9586, -77.3570),
    ("tysons", "VA"): (38.9187, -77.2311),
    ("mclean", "VA"): (38.9339, -77.1773),
    ("richmond", "VA"): (37.5407, -77.4360),
    ("virginia beach", "VA"): (36.8529, -75.9780),
    ("bethesda", "MD"): (38.9847, -77.0947),
    ("baltimore", "MD"): (39.2904, -76.6122),
    ("rockville", "MD"): (39.0840, -77.1528),
    ("seattle", "WA"): (47.6062, -122.3321),
    ("bellevue", "WA"): (47.6101, -122.2015),
    ("tacoma", "WA"): (47.2529, -122.4443),
    ("spokane", "WA"): (47.6588, -117.4260),
    ("denver", "CO"): (39.7392, -104.9903),
    ("aurora", "CO"): (39.7294, -104.8319),
    ("boulder", "CO"): (40.0150, -105.2705),
    ("colorado springs", "CO"): (38.8339, -104.8214),
    ("phoenix", "AZ"): (33.4484, -112.0740),
    ("scottsdale", "AZ"): (33.4942, -111.9261),
    ("tempe", "AZ"): (33.4255, -111.9400),
    ("mesa", "AZ"): (33.4152, -111.8315),
    ("tucson", "AZ"): (32.2226, -110.9747),
    ("minneapolis", "MN"): (44.9778, -93.2650),
    ("st. paul", "MN"): (44.9537, -93.0900),
    ("saint paul", "MN"): (44.9537, -93.0900),
    ("bloomington", "MN"): (44.8408, -93.2983),
    ("detroit", "MI"): (42.3314, -83.0458),
    ("southfield", "MI"): (42.4734, -83.2219),
    ("troy", "MI"): (42.6064, -83.1498),
    ("grand rapids", "MI"): (42.9634, -85.6681),
    ("cleveland", "OH"): (41.4993, -81.6944),
    ("columbus", "OH"): (39.9612, -82.9988),
    ("cincinnati", "OH"): (39.1031, -84.5120),
    ("st. louis", "MO"): (38.6270, -90.1994),
    ("saint louis", "MO"): (38.6270, -90.1994),
    ("kansas city", "MO"): (39.0997, -94.5786),
    ("charlotte", "NC"): (35.2271, -80.8431),
    ("raleigh", "NC"): (35.7796, -78.6382),
    ("durham", "NC"): (35.9940, -78.8986),
    ("nashville", "TN"): (36.1627, -86.7816),
    ("memphis", "TN"): (35.1495, -90.0490),
    ("knoxville", "TN"): (35.9606, -83.9207),
    ("indianapolis", "IN"): (39.7684, -86.1581),
    ("milwaukee", "WI"): (43.0389, -87.9065),
    ("madison", "WI"): (43.0731, -89.4012),
    ("portland", "OR"): (45.5152, -122.6784),
    ("las vegas", "NV"): (36.1699, -115.1398),
    ("henderson", "NV"): (36.0395, -114.9817),
    ("reno", "NV"): (39.5296, -119.8138),
    ("salt lake city", "UT"): (40.7608, -111.8910),
    ("new orleans", "LA"): (29.9511, -90.0715),
    ("baton rouge", "LA"): (30.4515, -91.1871),
    ("hartford", "CT"): (41.7658, -72.6734),
    ("stamford", "CT"): (41.0534, -73.5387),
    ("new haven", "CT"): (41.3083, -72.9279),
    ("newark", "NJ"): (40.7357, -74.1724),
    ("jersey city", "NJ"): (40.7178, -74.0431),
    ("hoboken", "NJ"): (40.7440, -74.0324),
    ("princeton", "NJ"): (40.3573, -74.6672),
    ("atlantic city", "NJ"): (39.3643, -74.4229),
    ("honolulu", "HI"): (21.3069, -157.8583),
    ("albuquerque", "NM"): (35.0844, -106.6504),
    ("omaha", "NE"): (41.2565, -95.9345),
    ("oklahoma city", "OK"): (35.4676, -97.5164),
    ("tulsa", "OK"): (36.1540, -95.9928),
    ("louisville", "KY"): (38.2527, -85.7585),
    ("lexington", "KY"): (38.0406, -84.5037),
    ("birmingham", "AL"): (33.5186, -86.8104),
    ("charleston", "SC"): (32.7765, -79.9311),
    ("columbia", "SC"): (34.0007, -81.0348),
    ("des moines", "IA"): (41.5868, -93.6250),
    ("wilmington", "DE"): (39.7391, -75.5398),
    ("providence", "RI"): (41.8240, -71.4128),
    ("boise", "ID"): (43.6150, -116.2023),
    ("anchorage", "AK"): (61.2181, -149.9003),
    ("little rock", "AR"): (34.7465, -92.2896),
}

STATE_COORDS: dict[str, tuple[float, float]] = {
    "AL": (32.8067, -86.7911), "AK": (61.3707, -152.4044), "AZ": (33.7298, -111.4312),
    "AR": (34.9697, -92.3731), "CA": (36.1162, -119.6816), "CO": (39.0598, -105.3111),
    "CT": (41.5978, -72.7554), "DE": (39.3185, -75.5071), "DC": (38.8974, -77.0268),
    "FL": (27.7663, -81.6868), "GA": (33.0406, -83.6431), "HI": (21.0943, -157.4983),
    "ID": (44.2405, -114.4788), "IL": (40.3495, -88.9861), "IN": (39.8494, -86.2583),
    "IA": (42.0115, -93.2105), "KS": (38.5266, -96.7265), "KY": (37.6681, -84.6701),
    "LA": (31.1695, -91.8678), "ME": (44.6939, -69.3819), "MD": (39.0639, -76.8021),
    "MA": (42.2302, -71.5301), "MI": (43.3266, -84.5361), "MN": (45.6945, -93.9002),
    "MS": (32.7416, -89.6787), "MO": (38.4561, -92.2884), "MT": (46.9219, -110.4544),
    "NE": (41.1254, -98.2681), "NV": (38.3135, -117.0554), "NH": (43.4525, -71.5639),
    "NJ": (40.2989, -74.5210), "NM": (34.8405, -106.2485), "NY": (42.1657, -74.9481),
    "NC": (35.6301, -79.8064), "ND": (47.5289, -99.7840), "OH": (40.3888, -82.7649),
    "OK": (35.5653, -96.9289), "OR": (44.5720, -122.0709), "PA": (40.5908, -77.2098),
    "RI": (41.6809, -71.5118), "SC": (33.8569, -80.9450), "SD": (44.2998, -99.4388),
    "TN": (35.7478, -86.6923), "TX": (31.0545, -97.5635), "UT": (40.1500, -111.8624),
    "VT": (44.0459, -72.7107), "VA": (37.7693, -78.1700), "WA": (47.4009, -121.4905),
    "WV": (38.4912, -80.9545), "WI": (44.2685, -89.6165), "WY": (42.7560, -107.3025),
}


def _jitter(seed_text: str, lat: float, lon: float, scale: float = 0.035) -> tuple[float, float]:
    """Deterministic tiny offset so multiple towers in the same city don't stack on 1 pixel."""
    h = hashlib.sha1(seed_text.encode()).digest()
    dx = ((h[0] / 255.0) - 0.5) * 2.0 * scale
    dy = ((h[1] / 255.0) - 0.5) * 2.0 * scale
    return round(lat + dx, 5), round(lon + dy, 5)


class Geocoder:
    def __init__(self, cache_path: Path, use_nominatim: bool = True, max_new_lookups: int = 15):
        self.cache_path = cache_path
        self.use_nominatim = use_nominatim
        self.max_new_lookups = max_new_lookups
        self.lookups_done = 0
        self.cache: dict[str, list[float]] = {}
        if cache_path.exists():
            try:
                self.cache = json.loads(cache_path.read_text(encoding="utf-8"))
            except Exception:
                self.cache = {}

    def save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(self.cache, indent=2, sort_keys=True), encoding="utf-8")

    def geocode(
        self,
        name: str,
        address: str,
        city: str,
        state: str,
        zip_code: str = "",
    ) -> tuple[float | None, float | None]:
        state = (state or "").strip().upper()
        city_clean = (city or "").strip().lower()
        zip_clean = "".join(ch for ch in (zip_code or "") if ch.isdigit())[:5]
        zip_key = f"zip:{zip_clean}" if len(zip_clean) == 5 else ""
        cache_key = f"{city_clean}|{state}|{zip_clean}".strip("|")

        # 1. Exact ZIP cache hit
        if zip_key and zip_key in self.cache:
            lat, lon = self.cache[zip_key]
            return _jitter(name + address, lat, lon, scale=0.012)

        # 2. City cache hit
        if cache_key and cache_key in self.cache:
            lat, lon = self.cache[cache_key]
            return _jitter(name + address, lat, lon, scale=0.02)

        # 3. Fast, free US ZIP centroid lookup via Zippopotam.us (cached permanently)
        if len(zip_clean) == 5:
            try:
                req = urllib.request.Request(
                    f"https://api.zippopotam.us/us/{zip_clean}",
                    headers={"User-Agent": "CREDistressRadar/1.0"},
                )
                with urllib.request.urlopen(req, timeout=6) as r:
                    data = json.loads(r.read().decode("utf-8"))
                places = data.get("places") or []
                if places:
                    lat = float(places[0]["latitude"])
                    lon = float(places[0]["longitude"])
                    self.cache[zip_key] = [lat, lon]
                    return _jitter(name + address, lat, lon, scale=0.012)
            except Exception:
                pass

        # 4. Built-in major US city centroid
        if (city_clean, state) in CITY_COORDS:
            lat, lon = CITY_COORDS[(city_clean, state)]
            return _jitter(name + address, lat, lon, scale=0.03)

        # 5. Optional polite Nominatim lookup for smaller cities without valid ZIP
        if self.use_nominatim and self.lookups_done < self.max_new_lookups and city_clean and state:
            query = f"{city}, {state}, USA".strip()
            url = (
                "https://nominatim.openstreetmap.org/search?format=json&limit=1&q="
                + urllib.parse.quote(query)
            )
            try:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "CREDistressRadar contact@credistressradar.org"},
                )
                with urllib.request.urlopen(req, timeout=8) as r:
                    data = json.loads(r.read().decode("utf-8"))
                self.lookups_done += 1
                time.sleep(1.05)
                if data:
                    lat, lon = float(data[0]["lat"]), float(data[0]["lon"])
                    self.cache[cache_key] = [lat, lon]
                    return _jitter(name + address, lat, lon, scale=0.02)
            except Exception:
                self.lookups_done += 1

        # 6. State centroid fallback
        if state in STATE_COORDS:
            lat, lon = STATE_COORDS[state]
            return _jitter(name + address + city, lat, lon, scale=0.18)

        return None, None
