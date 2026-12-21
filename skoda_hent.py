"""Henter bilens batteriniveau fra Škodas officielle API og gemmer et minimalt udtræk i docs/data/bil.json.
Siden er offentlig, så kun batteri, ladestatus og stik gemmes. Aldrig position, adresse, nummerplade eller VIN.
Nøgle og VIN læses fra miljøvariablerne SKODA_API_KEY og SKODA_VIN (GitHub secrets)."""
import json, os, sys, datetime as dt
import requests

BASE = "https://public.api.connect.skoda-auto.cz"
UD = os.path.join(sys.argv[1] if len(sys.argv) > 1 else "docs/data", "bil.json")
nøgle, vin = os.environ.get("SKODA_API_KEY", "").strip(), os.environ.get("SKODA_VIN", "").strip()
if not nøgle or not vin:
    print("::warning::Skoda: mangler SKODA_API_KEY eller SKODA_VIN, springer over.")
    sys.exit(0)

try:
    r = requests.get(f"{BASE}/api/v1/vehicles/{vin}", params={"include": "charging"},
                     headers={"X-API-Key": nøgle, "Accept": "application/json"}, timeout=30)
except requests.RequestException as e:
    print("::warning::Skoda: ingen forbindelse (", type(e).__name__, ")"); sys.exit(0)
udloeber = r.headers.get("X-API-Key-Expires-At")
if r.status_code != 200:
    print(f"::warning::Skoda: svar {r.status_code}. Er nøglen udløbet eller afvist? Lav en ny i MyŠkoda-appen.")
    sys.exit(0)
try:
    ch = r.json()["vehicle"]["charging"]
    st, bat = ch["status"], ch["status"]["battery"]
    soc = int(bat["stateOfChargeInPercent"])
except Exception as e:
    print("::warning::Skoda: uventet svar (", type(e).__name__, ")"); sys.exit(0)

ud = {
    "opdateret": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "aflaest": ch.get("carCapturedTimestamp"),
    "soc": soc,
    "raekkevidde_km": round(bat.get("remainingCruisingRangeInMeters", 0) / 1000),
    "ladestatus": st.get("state"),
    "stik": st.get("plugConnectionState"),
    "effekt_kw": st.get("chargePowerInKw"),
    "maal_soc": (ch.get("settings") or {}).get("targetStateOfChargeInPercent"),
    "noegle_udloeber": udloeber,
}
if udloeber:
    dage = (dt.datetime.fromisoformat(udloeber.replace("Z", "+00:00")) - dt.datetime.now(dt.timezone.utc)).days
    if dage < 21:
        print(f"::warning::Skoda-nøglen udløber om {dage} dage. Lav en ny i MyŠkoda-appen og skift secret SKODA_API_KEY.")
os.makedirs(os.path.dirname(UD), exist_ok=True)
json.dump(ud, open(UD, "w"), ensure_ascii=False, indent=1)
print(f"Skoda: batteri {soc} %, status {ud['ladestatus']}, aflæst {ud['aflaest']}")
