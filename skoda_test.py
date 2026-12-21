"""Engangstest af Škodas officielle API. Skriver kun status, nøgleudløb, grænser og FELTNAVNE.
Ingen værdier (position, VIN osv.) skrives, fordi loggen er offentlig."""
import os, sys, requests

BASE = "https://public.api.connect.skoda-auto.cz"
nøgle, vin = os.environ.get("SKODA_API_KEY", "").strip(), os.environ.get("SKODA_VIN", "").strip()
if not nøgle or not vin:
    sys.exit("Mangler SKODA_API_KEY eller SKODA_VIN som secret.")

def felter(x, sti=""):
    if isinstance(x, dict):
        for k, v in x.items():
            yield from felter(v, sti + "." + k if sti else k)
    elif isinstance(x, list):
        yield sti + "[]", "liste(" + str(len(x)) + ")"
    else:
        yield sti, type(x).__name__

r = requests.get(f"{BASE}/api/v1/vehicles/{vin}", headers={"X-API-Key": nøgle, "Accept": "application/json"}, timeout=30)
print("Status:", r.status_code)
for h in ("X-API-Key-Expires-At", "RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset", "Retry-After"):
    if h in r.headers: print(h + ":", r.headers[h])
try:
    d = r.json()
except Exception:
    print("Svaret var ikke JSON, længde", len(r.text)); sys.exit(1)
if r.status_code != 200:
    print("Fejlkode:", d.get("code") or d.get("error") or list(d.keys())); sys.exit(1)
print("Felter (navn: type):")
for s, t in felter(d):
    print(" ", s, ":", t)
c = d.get("charging") or {}
for k in ("state", "chargingState", "stateOfCharge", "soc", "chargeType"):
    if k in c and isinstance(c[k], (str, int, float)): print("charging." + k, "=", c[k])
