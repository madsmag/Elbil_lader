#!/usr/bin/env python3
"""
Elbil-lader: forudsiger elprisen (DK2) 4 dage frem og finder billigste ladeplan.

Installer:   pip install pandas numpy requests lightgbm
Eksempel:    python elbil_lader.py --behov "2026-11-23 07:00=25" --behov "2026-11-25 07:00=30"
             (--behov "klar-tidspunkt=kWh der skal tilføjes inden da", kan gentages)
Flag:        --effekt 11   --refresh (hent data igen)   --backtest (vis modelkvalitet)
             --sammenlign (backtest med forskellige vægtninger af nyere data)
             --halvering 180 (halveringstid i dage for datavægt, 0 = fra)
             --ingen-kalibrering (slå justering af intervallerne fra)
Kroner:      --kroner-backtest (simulér dit ladebehov og se besparelsen i kroner)
             --sim-kwh 25 --sim-klar 07:00 --sim-tid 22:00 --sim-dage 1,2,3 --backtest-dage 60
             --min-besparelse 5 (kr, grænse for at anbefale at vente)
Tariffer:    --netselskaber (liste)   --netselskab "radius" eller nummer   --vis-tariffer
             --tarifkode KODE (vælg en anden nettarif)   --tillaeg 0.05 (leverandør, kr/kWh ekskl. moms)

Datakilder (gratis, ingen nøgle):
  - Priser:  Energi Data Service (Energinet)
  - Vejr:    Open-Meteo (vind, sol, temperatur: historik + 7 dages prognose)
"""
import argparse
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

try:
    import lightgbm as lgb
except ImportError:
    sys.exit("Mangler lightgbm. Kør: pip install pandas numpy requests lightgbm")

# ----------------------------------------------------------------------------
# INDSTILLINGER - TILPAS DISSE
# ----------------------------------------------------------------------------
OMRAADE = "DK2"
TZ = "Europe/Copenhagen"
HISTORIK_DAGE = 730          # træningsdata
HORISONT_DAGE = 4            # hvor langt frem vi planlægger
MIN_BESPARELSE_KR = 5.0      # under dette anbefales bare at lade straks
HALVERING_DAGE = 180         # nyere data vægtes højere; data halveres i vægt pr. X dage (0 = fra)
KALIBRERING_DAGE = 30        # de seneste dage bruges til at justere bias og intervaller
CACHE = Path("cache")
CACHE.mkdir(exist_ok=True)

# !!! PLACEHOLDERS - SKAL ERSTATTES MED DINE EGNE TAL (kr/kWh, ekskl. moms) !!!
# Nettarif fra dit netselskab (varierer over døgnet). Kig på din seneste faktura/netselskabets hjemmeside.
TARIF_PR_TIME = {h: 0.40 for h in range(24)}
TARIF_PR_TIME.update({h: 0.20 for h in range(0, 6)})     # nat (PLACEHOLDER)
TARIF_PR_TIME.update({h: 1.00 for h in range(17, 21)})   # spidslast (PLACEHOLDER)
# Faste tillæg pr. kWh: Energinet-tariffer + elafgift + leverandørens tillæg (PLACEHOLDER)
EKSTRA_PR_KWH = 0.30
MOMS = 1.25

# Vejrpunkter, der gennemsnitliges (Sjælland, Vestjylland, Lolland-Falster)
PUNKTER = [(55.68, 12.57), (55.48, 8.45), (54.90, 11.00)]
VEJR_VAR = "temperature_2m,wind_speed_100m,shortwave_radiation"


# ----------------------------------------------------------------------------
# DATA
# ----------------------------------------------------------------------------
def frisk(fil, refresh, max_timer):
    return (not refresh) and fil.exists() and (time.time() - fil.stat().st_mtime) < max_timer * 3600


def eds_hent(datasaet, kolonner, start, slut, omraade=None):
    params = {
        "start": start.strftime("%Y-%m-%dT%H:%M"),
        "end": slut.strftime("%Y-%m-%dT%H:%M"),
        "filter": json.dumps({"PriceArea": [omraade or OMRAADE]}),
        "columns": ",".join(kolonner),
        "sort": f"{kolonner[0]} asc",
        "limit": 0,
    }
    r = hent_med_genforsoeg(f"https://api.energidataservice.dk/dataset/{datasaet}", params)
    return pd.DataFrame(r.json()["records"])


def hent_priser(refresh, omraade=None):
    """Timepriser i kr/kWh (spot, ekskl. afgifter/moms), UTC-indeks."""
    omraade = omraade or OMRAADE
    fil = CACHE / f"priser_{omraade}.csv"
    if frisk(fil, refresh, 3):
        s = pd.read_csv(fil, index_col=0, parse_dates=True)["pris"]
        s.index = pd.to_datetime(s.index, utc=True)
        return s

    nu = pd.Timestamp.now(tz="UTC").tz_localize(None)
    start = nu - pd.Timedelta(days=HISTORIK_DAGE)
    slut = nu + pd.Timedelta(days=2)
    skift = pd.Timestamp("2025-10-01")  # day-ahead gik over til 15-min opløsning
    dele = []

    if start < skift:
        try:
            d = eds_hent("Elspotprices", ["HourUTC", "SpotPriceDKK"], start, min(slut, skift), omraade)
            dele.append(d.rename(columns={"HourUTC": "tid", "SpotPriceDKK": "pris"}))
        except Exception as e:
            print(f"Advarsel: kunne ikke hente Elspotprices ({e})")
    try:
        d = eds_hent("DayAheadPrices", ["TimeUTC", "DayAheadPriceDKK"], max(start, skift), slut, omraade)
        dele.append(d.rename(columns={"TimeUTC": "tid", "DayAheadPriceDKK": "pris"}))
    except Exception as e:
        print(f"Advarsel: kunne ikke hente DayAheadPrices ({e})")

    dele = [d for d in dele if len(d)]
    if not dele:
        sys.exit("Kunne ikke hente priser. Tjek internet/datasætnavne på energidataservice.dk")
    df = pd.concat(dele)
    df["tid"] = pd.to_datetime(df["tid"], utc=True)
    df["pris"] = pd.to_numeric(df["pris"], errors="coerce") / 1000.0  # DKK/MWh -> kr/kWh
    s = df.dropna().set_index("tid")["pris"].sort_index()
    s = s.resample("h").mean().dropna()  # 15-min -> time
    s.rename("pris").to_csv(fil)
    return s


def hent_vejr(refresh):
    fil = CACHE / "vejr.csv"
    if frisk(fil, refresh, 3):
        v = pd.read_csv(fil, index_col=0, parse_dates=True)
        v.index = pd.to_datetime(v.index, utc=True)
        return v

    idag = pd.Timestamp.now(tz="UTC").normalize()
    start = (idag - pd.Timedelta(days=HISTORIK_DAGE)).strftime("%Y-%m-%d")
    arkiv_slut = (idag - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
    frames = []
    for lat, lon in PUNKTER:
        basis = {"latitude": lat, "longitude": lon, "hourly": VEJR_VAR, "timezone": "UTC", "wind_speed_unit": "ms"}
        a = hent_med_genforsoeg("https://archive-api.open-meteo.com/v1/archive",
                                {**basis, "start_date": start, "end_date": arkiv_slut},
                                timeout=120, kilde="Open-Meteo")
        p = hent_med_genforsoeg("https://api.open-meteo.com/v1/forecast",
                                {**basis, "past_days": 10, "forecast_days": 7},
                                timeout=120, kilde="Open-Meteo")
        dfs = []
        for r in (a, p):
            d = pd.DataFrame(r.json()["hourly"])
            d["time"] = pd.to_datetime(d["time"], utc=True)
            dfs.append(d.set_index("time"))
        frames.append(dfs[0].combine_first(dfs[1]))  # arkiv hvor muligt, ellers prognose
    v = pd.concat(frames).groupby(level=0).mean().sort_index()
    v = v.rename(columns={"temperature_2m": "temp", "wind_speed_100m": "vind", "shortwave_radiation": "sol"})
    v.to_csv(fil)
    return v


def hent_gaspris(refresh):
    """Dagsslutkurs for TTF-gas (EUR/MWh) fra Yahoo Finance, indekseret fra det døgn, hvor prisen er kendt
    (næste dag kl. 00 UTC, så den aldrig bruges før den er kendt). Uofficiel kilde. Returnerer None ved fejl."""
    fil = CACHE / "gas_ttf.csv"
    if frisk(fil, refresh, 6):
        g = pd.read_csv(fil, index_col=0, parse_dates=True)["ttf"]
        g.index = pd.to_datetime(g.index, utc=True)
        return g
    try:
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/TTF=F",
                         params={"range": "3y", "interval": "1d"}, headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
        r.raise_for_status()
        res = r.json()["chart"]["result"][0]
        g = pd.Series(res["indicators"]["quote"][0]["close"],
                      index=pd.to_datetime(res["timestamp"], unit="s", utc=True).normalize() + pd.Timedelta(days=1)).dropna()
        g = g[~g.index.duplicated(keep="last")].rename("ttf")
        if len(g) < 100:
            raise ValueError(f"kun {len(g)} datapunkter")
    except Exception as ex:
        print(f"Advarsel: gaspris kunne ikke hentes ({type(ex).__name__}: {ex}). Modellen kører uden.")
        return None
    g.to_csv(fil)
    return g


NABOER = ("DE", "SE4", "NO2")


def hent_nabopriser(refresh):
    """Day-ahead-priser i Tyskland, Sydsverige og Sydnorge (kr/kWh). Afspejler gas, kul og CO2-niveauet.
    Returnerer None, hvis det ikke kan hentes."""
    try:
        kol = {n: hent_priser(refresh, n) for n in NABOER}
    except BaseException as ex:
        if isinstance(ex, KeyboardInterrupt):
            raise
        print(f"Advarsel: priser i nabolandene kunne ikke hentes ({type(ex).__name__}). Modellen kører uden.")
        return None
    return pd.DataFrame(kol)


EKSTRA_PUNKTER = {"anholt": (56.6, 11.2), "hornsrev": (55.5, 7.9), "kriegers": (55.0, 12.9), "de_nord": (54.0, 9.0),
                  "de_balt": (54.2, 12.1), "de_midt": (51.5, 10.0), "se_syd": (56.2, 13.5)}


def hent_ekstra_vejr(refresh):
    """Vind (100 m) og sol ved havvindmølleparker, i Nordtyskland og Sydsverige. Priserne i Danmark følger
    også vejret i nabolandene. Returnerer None, hvis det ikke kan hentes (modellen kører så uden)."""
    fil = CACHE / "vejr_ekstra.csv"
    if frisk(fil, refresh, 3):
        v = pd.read_csv(fil, index_col=0, parse_dates=True)
        v.index = pd.to_datetime(v.index, utc=True)
        return v
    try:
        idag = pd.Timestamp.now(tz="UTC").normalize()
        start = (idag - pd.Timedelta(days=HISTORIK_DAGE)).strftime("%Y-%m-%d")
        arkiv_slut = (idag - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
        kol = {}
        for navn, (lat, lon) in EKSTRA_PUNKTER.items():
            basis = {"latitude": lat, "longitude": lon, "hourly": "wind_speed_100m,shortwave_radiation",
                     "timezone": "UTC", "wind_speed_unit": "ms"}
            a = hent_med_genforsoeg("https://archive-api.open-meteo.com/v1/archive",
                                    {**basis, "start_date": start, "end_date": arkiv_slut}, timeout=120, kilde="Open-Meteo")
            p = hent_med_genforsoeg("https://api.open-meteo.com/v1/forecast",
                                    {**basis, "past_days": 10, "forecast_days": 7}, timeout=120, kilde="Open-Meteo")
            dfs = []
            for r in (a, p):
                d = pd.DataFrame(r.json()["hourly"])
                d["time"] = pd.to_datetime(d["time"], utc=True)
                dfs.append(d.set_index("time"))
            d = dfs[0].combine_first(dfs[1])
            kol["w_" + navn] = d["wind_speed_100m"]
            kol["s_" + navn] = d["shortwave_radiation"]
    except BaseException as ex:      # SystemExit fra hent_med_genforsoeg må ikke stoppe hele kørslen
        if isinstance(ex, KeyboardInterrupt):
            raise
        print(f"Advarsel: vejr fra nabolandene kunne ikke hentes ({type(ex).__name__}). Modellen kører uden.")
        return None
    v = pd.DataFrame(kol).sort_index()
    ud = pd.DataFrame(index=v.index)
    ud["w_hav"] = v[["w_anholt", "w_hornsrev", "w_kriegers"]].mean(axis=1)
    ud["w_de"] = v[["w_de_nord", "w_de_balt", "w_de_midt"]].mean(axis=1)
    ud["w_se"] = v["w_se_syd"]
    ud["s_de"] = v["s_de_midt"]
    ud["w_hav_24t"] = ud["w_hav"].rolling(24, min_periods=12).mean()
    ud["w_de_24t"] = ud["w_de"].rolling(24, min_periods=12).mean()
    ud.to_csv(fil)
    return ud



# ----------------------------------------------------------------------------
# TARIFFER: netselskab, Energinet og elafgift fra Energi Data Service (DatahubPricelist)
# ----------------------------------------------------------------------------
ENERGINET_GLN = "5790000432752"
ENERGINET_KODER = {"systemtarif": "41000", "nettarif (Energinet)": "40000", "elafgift": "EA-001"}
# Reserveværdier (kr/kWh ekskl. moms, 2026-satser), hvis satserne ikke kan hentes
RESERVE = {"systemtarif": 0.072, "nettarif (Energinet)": 0.043, "elafgift": 0.008}
PRISKOL = [f"Price{i}" for i in range(1, 25)]
TARIF_KOL = ["ChargeOwner", "GLN_Number", "ChargeType", "ChargeTypeCode", "Note",
             "ValidFrom", "ValidTo"] + PRISKOL
NOTE_C = r"tarif\s*c\b|\bc[- ]?(?:kunde|forbrug|tarif)"   # almindelig forbrugstarif for husholdninger
NOTE_UDE = r"produc|produk|flex|egen|abo|rabat|refusion|reduc"  # springes over, medmindre --tarifkode bruges


def laes_tariffer(df):
    df = df.copy()
    df["ChargeTypeCode"] = df["ChargeTypeCode"].astype(str)
    df["GLN_Number"] = df["GLN_Number"].astype(str)
    df["Note"] = df["Note"].fillna("").astype(str)
    for c in PRISKOL:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["fra"] = pd.to_datetime(df["ValidFrom"], errors="coerce")
    df["til"] = pd.to_datetime(df["ValidTo"], errors="coerce").fillna(pd.Timestamp("2100-01-01"))
    return df.dropna(subset=["fra"])


def hent_med_genforsoeg(url, params, forsoeg=6, timeout=180, kilde="Energi Data Service"):
    """GET med ventetid og nyt forsøg ved 429, serverfejl, timeout og netværksfejl."""
    sidste = ""
    for i in range(forsoeg):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            if r.status_code not in (429, 500, 502, 503, 504):
                r.raise_for_status()
                return r
            sidste = f"svarede {r.status_code}"
            try:
                vent = float(r.headers.get("Retry-After", ""))
            except ValueError:
                vent = 10 * 2 ** i          # 10, 20, 40, 80, 160 sek.
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            sidste = f"fejlede ({type(e).__name__})"
            vent = 10 * 2 ** i
        if i == forsoeg - 1:
            break
        vent = min(max(vent, 5), 120)
        print(f"{kilde} {sidste}. Venter {vent:.0f} sek. og prøver igen ({i + 1}/{forsoeg - 1}) ...")
        time.sleep(vent)
    sys.exit(f"{kilde} {sidste} efter {forsoeg} forsøg. Prøv igen senere.")


def hent_tariffer(refresh):
    fil = CACHE / "tariffer.csv"
    if frisk(fil, refresh, 12):
        return laes_tariffer(pd.read_csv(fil, dtype=str))
    idag = pd.Timestamp.now(tz=TZ).normalize().tz_localize(None)
    start = (idag - pd.Timedelta(days=3 * 365)).strftime("%Y-%m-%d")
    slut = (idag + pd.Timedelta(days=200)).strftime("%Y-%m-%d")
    dele = []
    for filt in ({"ChargeType": ["D03"]}, {"ChargeTypeCode": list(ENERGINET_KODER.values())}):
        params = {"start": start, "end": slut, "filter": json.dumps(filt),
                  "columns": ",".join(TARIF_KOL), "limit": 0}
        r = hent_med_genforsoeg("https://api.energidataservice.dk/dataset/DatahubPricelist", params)
        dele.append(pd.DataFrame(r.json()["records"]))
        time.sleep(2)  # skån API'et mellem de to kald
    dele = [d for d in dele if len(d)]
    if not dele:
        sys.exit("Kunne ikke hente tariffer fra Energi Data Service (DatahubPricelist).")
    df = pd.concat(dele).drop_duplicates()
    df.to_csv(fil, index=False)
    return laes_tariffer(df)


def gyldige(df, lokal_naiv):
    return df[(df["fra"] <= lokal_naiv) & (df["til"] > lokal_naiv)]


def netselskaber(df):
    nu = pd.Timestamp.now(tz=TZ).tz_localize(None)
    g = gyldige(df, nu)
    g = g[(g["ChargeType"] == "D03") & (g["GLN_Number"] != ENERGINET_GLN)
          & g["ChargeOwner"].notna() & g["Price1"].notna()]
    return sorted(g["ChargeOwner"].unique())


def find_netselskab(df, navn):
    liste = netselskaber(df)
    if navn.strip().isdigit():
        i = int(navn) - 1
        if 0 <= i < len(liste):
            return liste[i]
        sys.exit(f"Nummer {navn} findes ikke. Kør med --netselskaber for at se listen.")
    fund = [n for n in liste if navn.lower() in n.lower()]
    exact = [n for n in liste if n.lower() == navn.lower()]
    if len(exact) == 1:
        return exact[0]
    if len(fund) == 1:
        return fund[0]
    if not fund:
        sys.exit(f"Intet netselskab matcher '{navn}'. Kør med --netselskaber for at se listen.")
    sys.exit("Flere netselskaber matcher: " + "; ".join(fund) + ". Skriv navnet mere præcist.")


def vaelg_nettarif_raekker(df, ejer, kode=None):
    r = df[(df["ChargeOwner"] == ejer) & (df["ChargeType"] == "D03")]
    if kode:
        return r[r["ChargeTypeCode"] == str(kode)]
    c = r[r["Note"].str.contains(NOTE_C, case=False, regex=True)
          & ~r["Note"].str.contains(NOTE_UDE, case=False, regex=True)]
    if c.empty:
        c = r[~r["Note"].str.contains(NOTE_UDE, case=False, regex=True)]
    # Rækker med kun 0 i priserne er typisk rabat-/dummyrækker, ikke den rigtige tarif
    ikke_nul = c[c[PRISKOL].max(axis=1) > 0]
    return ikke_nul if not ikke_nul.empty else c


def pris_paa(raekker, lokal_naiv):
    """Pris (kr/kWh) for hver lokal time. PriceN gælder lokal time N-1; en dagspris fylder alle timer."""
    ud = np.full(len(lokal_naiv), np.nan)
    brugte = set()
    for i, ts in enumerate(lokal_naiv):
        g = gyldige(raekker, ts)
        if g.empty:
            continue
        g = g.assign(_tim=g["Price24"].notna().astype(int)).sort_values(
            ["_tim", "fra", "ChargeTypeCode"], ascending=[False, False, True])
        r = g.iloc[0]
        p = r[f"Price{ts.hour + 1}"]
        if pd.isna(p):
            p = r["Price1"]
        ud[i] = p
        brugte.add((r["ChargeTypeCode"], r["Note"]))
    return ud, brugte


def vis_tariffer(df, navn):
    ejer = find_netselskab(df, navn)
    nu = pd.Timestamp.now(tz=TZ).tz_localize(None)
    g = gyldige(df[(df["ChargeOwner"] == ejer) & (df["ChargeType"] == "D03")], nu)
    print(f"\nTariffer for {ejer} (gyldige nu, kr/kWh ekskl. moms):")
    print(f"{'Kode':<10}{'Beskrivelse':<38}{'Laveste':>9}{'Højeste':>9}")
    valgt = vaelg_nettarif_raekker(df, ejer)
    valgte = set(valgt["ChargeTypeCode"])
    for _, r in g.sort_values("ChargeTypeCode").iterrows():
        p = r[PRISKOL].dropna()
        if p.empty:
            continue
        mark = "  <- bruges som standard" if r["ChargeTypeCode"] in valgte else ""
        print(f"{r['ChargeTypeCode']:<10}{r['Note'][:36]:<38}{p.min():>9.3f}{p.max():>9.3f}{mark}")
    print("\nTjek mod din faktura. Vælg en anden med --tarifkode KODE.")


def lav_tillaeg(df, navn, idx_utc, kode, leverandoer):
    """Samlet tillæg til spotprisen (kr/kWh ekskl. moms) for hver time: nettarif + Energinet + afgift + leverandør."""
    ejer = find_netselskab(df, navn)
    lokal = idx_utc.tz_convert(TZ).tz_localize(None)
    net, brugte = pris_paa(vaelg_nettarif_raekker(df, ejer, kode), lokal)
    if np.isnan(net).any():
        sys.exit(f"Fandt ikke nettarif for hele perioden hos {ejer}. Brug --vis-tariffer og --tarifkode.")
    if net.max() < 0.05:
        print(f"\nADVARSEL: nettariffen hos {ejer} er under 0,05 kr/kWh, hvilket ser forkert ud. "
              "Kør med --vis-tariffer og vælg rigtig række med --tarifkode.\n")
    dele = {}
    for navn_, k in ENERGINET_KODER.items():
        e = df[df["ChargeTypeCode"] == k]
        if (e["GLN_Number"] == ENERGINET_GLN).any():
            e = e[e["GLN_Number"] == ENERGINET_GLN]
        v = pris_paa(e, lokal)[0] if len(e) else np.full(len(lokal), np.nan)
        if np.isnan(v).any():
            print(f"Advarsel: kunne ikke finde {navn_} i data, bruger reserveværdi {RESERVE[navn_]:.3f} kr/kWh.")
            v = np.where(np.isnan(v), RESERVE[navn_], v)
        dele[navn_] = v
    print(f"\nTariffer (kr/kWh ekskl. moms) for {ejer}:")
    for kd, note in sorted(brugte):
        print(f"  Nettarif, kode {kd} '{note}': {net.min():.3f} - {net.max():.3f}")
    for navn_, v in dele.items():
        print(f"  {navn_}: {v.mean():.3f}")
    print(f"  Leverandørtillæg: {leverandoer:.3f}" + ("  (sæt med --tillaeg)" if leverandoer == 0 else ""))
    total = net + sum(dele.values()) + leverandoer
    return pd.Series(total, index=idx_utc)


# ----------------------------------------------------------------------------
# MODEL
# ----------------------------------------------------------------------------
def lav_features(df):
    """df: UTC-indeks med kolonner pris (NaN i fremtiden), temp, vind, sol."""
    df = df.reindex(pd.date_range(df.index.min(), df.index.max(), freq="h"))
    lokal = df.index.tz_convert(TZ)
    X = pd.DataFrame(index=df.index)
    X["time"] = lokal.hour
    X["ugedag"] = lokal.day_of_week
    X["maaned"] = lokal.month
    # Glat årstid (i stedet for dag på året, som kan få modellen til at "huske" bestemte datoer)
    vinkel = 2 * np.pi * (lokal.day_of_year.to_numpy() - 1) / 365.25
    X["aar_sin"] = np.sin(vinkel)
    X["aar_cos"] = np.cos(vinkel)
    X["temp"] = df["temp"]
    X["vind"] = df["vind"]
    X["sol"] = df["sol"]
    X["vind_24t"] = df["vind"].rolling(24, min_periods=12).mean()
    p = df["pris"]
    # Kun lags >= 96 timer, så de altid er kendt for mål op til 4 dage efter seneste kendte pris
    X["pris_lag96"] = p.shift(96)
    X["pris_lag168"] = p.shift(168)
    X["pris_niveau"] = p.shift(96).rolling(168, min_periods=48).mean()
    return df, X


def vaegte(index, halvering):
    """Vægt pr. træningsrække: nyere data tæller mere. None = ens vægt."""
    if halvering <= 0:
        return None
    alder_dage = np.asarray((index.max() - index) / pd.Timedelta(days=1), dtype=float)
    return 0.5 ** (alder_dage / halvering)


def traen(Xtr, ytr, vaegt=None):
    modeller = {}
    for navn, alpha in (("lav", 0.2), ("median", 0.5), ("hoej", 0.8)):
        m = lgb.LGBMRegressor(
            objective="quantile", alpha=alpha, n_estimators=400, learning_rate=0.05,
            num_leaves=31, min_child_samples=30, subsample=0.8, subsample_freq=1,
            colsample_bytree=0.8, verbose=-1,
        )
        m.fit(Xtr, ytr, sample_weight=vaegt)
        modeller[navn] = m
    return modeller


def forudsig(modeller, X):
    P = np.column_stack([modeller[n].predict(X) for n in ("lav", "median", "hoej")])
    P = np.sort(P, axis=1)  # sikrer lav <= median <= hoej
    return pd.DataFrame(P, index=X.index, columns=["lav", "median", "hoej"])


def kalibrering(modeller, Xcal, ycal):
    """Måler bias og interval-fejl på nyere data, som modellen ikke er trænet på.
    Returnerer korrektioner (kr/kWh), der lægges på prognoserne bagefter."""
    ycal = np.asarray(ycal, dtype=float)
    p = forudsig(modeller, Xcal)
    bias = float(np.median(ycal - p["median"].to_numpy()))
    p = p + bias
    n = len(ycal)
    niveau = min(1.0, 0.8 * (1 + 1 / n))
    # Hver side af intervallet må ramme ved siden af 20 % af gangene (20-80 %-interval)
    q_lav = float(np.quantile(p["lav"].to_numpy() - ycal, niveau))
    q_hoej = float(np.quantile(ycal - p["hoej"].to_numpy(), niveau))
    return {"bias": bias, "q_lav": q_lav, "q_hoej": q_hoej}


def anvend_kalibrering(p, k):
    out = p + k["bias"]
    out["lav"] = np.minimum(out["lav"] - k["q_lav"], out["median"])
    out["hoej"] = np.maximum(out["hoej"] + k["q_hoej"], out["median"])
    return out


def maal(p, yt):
    yt = np.asarray(yt, dtype=float)
    lav, med, hoej = (p[c].to_numpy() for c in ("lav", "median", "hoej"))
    return {
        "mae": float(np.mean(np.abs(med - yt))),
        "bias": float(np.mean(med - yt)),
        "daekning": float(np.mean((yt >= lav) & (yt <= hoej))),
        "under": float(np.mean(yt < lav)),
        "over": float(np.mean(yt > hoej)),
    }


def koer_backtest(df, X, dage, halvering, kalibrer):
    """Træner på alt før testperioden, kalibrerer på KALIBRERING_DAGE dage lige før den,
    og tester på de seneste `dage` dage. Returnerer målinger og prognoser."""
    y = df["pris"]
    kendt = y.notna()
    cut = y.dropna().index.max() - pd.Timedelta(days=dage)
    calstart = cut - pd.Timedelta(days=KALIBRERING_DAGE)
    tr = kendt & (X.index < calstart)
    cal = kendt & (X.index >= calstart) & (X.index < cut)
    te = kendt & (X.index >= cut)
    ald = tr | cal

    k = None
    if kalibrer:
        m1 = traen(X[tr], y[tr], vaegte(X.index[tr.to_numpy()], halvering))
        k = kalibrering(m1, X[cal], y[cal])
    # Som i den rigtige kørsel: endelig model trænes på alle data før testperioden
    m2 = traen(X[ald], y[ald], vaegte(X.index[ald.to_numpy()], halvering))
    raa = forudsig(m2, X[te])
    kal = anvend_kalibrering(raa, k) if k else None
    yt = y[te]
    base = X.loc[te, "pris_lag168"]
    ok = base.notna().to_numpy()
    mae_base = float(np.mean(np.abs(base.to_numpy()[ok] - yt.to_numpy()[ok])))
    return {"raa": maal(raa, yt), "kal": maal(kal, yt) if k else None,
            "mae_base": mae_base, "korr": k, "kal_p": kal if k else raa, "yt": yt}


def backtest(df, X, dage=60, halvering=HALVERING_DAGE, kalibrer=True):
    r = koer_backtest(df, X, dage, halvering, kalibrer)

    def linje(navn, m):
        print(f"  {navn:<14} MAE {m['mae']:.3f} | bias {m['bias']:+.3f} | "
              f"dækning {m['daekning']:.0%} | pris under interval {m['under']:.0%}, over {m['over']:.0%}")

    print(f"\nBacktest (sidste {dage} dage, datavægt-halvering {halvering} dage):")
    print(f"  MAE baseline:  {r['mae_base']:.3f} kr/kWh (samme time sidste uge)")
    linje("Uden kalibrering", r["raa"])
    if r["kal"]:
        linje("Kalibreret", r["kal"])
        k = r["korr"]
        print(f"  Korrektion fundet: bias {k['bias']:+.3f}, nedre {k['q_lav']:+.3f}, øvre {k['q_hoej']:+.3f} kr/kWh")
    print("  Ideel dækning er ca. 60 %, og 'under' og 'over' bør hver ligge omkring 20 %.")
    ugentlig = ((r["yt"] >= r["kal_p"]["lav"]) & (r["yt"] <= r["kal_p"]["hoej"])).astype(float)
    ugentlig = ugentlig.resample("W").mean()
    print("  Dækning pr. uge: " + ", ".join(f"{v:.0%}" for v in ugentlig.to_numpy()))


def sammenlign(df, X, dage=60):
    print(f"\nSammenligning af datavægt (backtest sidste {dage} dage, kalibreret):")
    print(f"  {'Halvering':<12}{'MAE':>8}{'Bias':>9}{'Dækn. uden':>12}{'Dækn. med':>11}")
    for h in (0, 90, 180, 365):
        r = koer_backtest(df, X, dage, h, True)
        navn = "ingen" if h == 0 else f"{h} dage"
        print(f"  {navn:<12}{r['kal']['mae']:>8.3f}{r['kal']['bias']:>+9.3f}"
              f"{r['raa']['daekning']:>12.0%}{r['kal']['daekning']:>11.0%}")


def kroner_backtest(df, Xs, tillaeg_fn, dage, halvering, kalibrer, kwh, effekt, klar, beslut_tid,
                    horisonter, min_bes):
    """Simulerer et ladebehov hver dag og sammenligner i kroner: lad straks, følg modellens råd
    og perfekt (kender facit). Modellen bruger kun priser, der var kendt på beslutningstidspunktet
    (model 2: j = antal dage efter sidste kendte dag)."""
    y = df["pris"]
    slut = y.dropna().index.max()
    cut = slut - pd.Timedelta(days=dage)
    calstart = cut - pd.Timedelta(days=KALIBRERING_DAGE)
    yv = y.reindex(Xs.index).to_numpy()
    tid, jj = Xs.index, Xs["j"].to_numpy()
    kendt = ~np.isnan(yv)
    tr, cal = kendt & (tid < calstart), kendt & (tid >= calstart) & (tid < cut)
    ald = tr | cal
    k = None
    if kalibrer:
        m1 = traen2(Xs[tr], yv[tr], vaegte(tid[tr], halvering))
        k = kalibrering2(m1, Xs[cal], yv[cal])
    m2 = traen2(Xs[ald], yv[ald], vaegte(tid[ald], halvering))
    te = tid >= cut
    raa = forudsig2(m2, Xs[te])
    pj_all = anvend_kalibrering2(raa, jj[te], k) if k else raa
    idx = df.index[(df.index >= cut) & (df.index <= slut)]
    tillaeg = tillaeg_fn(idx) if tillaeg_fn else None
    pris_akt = samlet_pris(y.loc[idx], tillaeg)
    pris_pred = {}
    for jv in sorted(set(jj[te])):
        mk = jj[te] == jv
        med = pd.Series(pj_all["median"].to_numpy()[mk], index=tid[te][mk]).reindex(idx)
        pris_pred[int(jv)] = samlet_pris(med, tillaeg)
    dag_nr = np.asarray(idx.tz_convert(TZ).normalize().tz_localize(None), dtype="datetime64[D]").astype(int)
    dag_serie = pd.Series(dag_nr, index=idx)

    th, tm = (int(v) for v in beslut_tid.split(":"))
    kh, km = (int(v) for v in klar.split(":"))
    cut_l = cut.tz_convert(TZ).tz_localize(None).normalize()
    slut_l = slut.tz_convert(TZ).tz_localize(None).normalize()

    def utc(naiv):
        return naiv.tz_localize(TZ, ambiguous=True, nonexistent="shift_forward").tz_convert("UTC")

    raekker = {h: [] for h in horisonter}
    for d in pd.date_range(cut_l + pd.Timedelta(days=1), slut_l, freq="D"):
        start = utc(d + pd.Timedelta(hours=th, minutes=tm)).ceil("h")
        # Day-ahead-priser for næste døgn offentliggøres ca. kl. 13
        kendt_til = utc(d + pd.Timedelta(days=2 if th >= 13 else 1))
        for h in horisonter:
            dl = utc(d + pd.Timedelta(days=h, hours=kh, minutes=km))
            vindue = idx[(idx >= start) & (idx < dl)]
            if start < cut or dl > slut + pd.Timedelta(hours=1) or len(vindue) * effekt < kwh:
                continue
            pa = pris_akt.loc[vindue]
            if pa.isna().any():
                continue
            sidste_kendte = (kendt_til - pd.Timedelta(hours=1)).tz_convert(TZ).tz_localize(None).normalize()
            sk = np.datetime64(sidste_kendte.date(), "D").astype(int)
            jv = np.clip(dag_serie.loc[vindue].to_numpy() - sk, 1, max(JS))
            prog = pd.Series([pris_pred[int(q)].loc[t] for q, t in zip(jv, vindue)], index=vindue)
            pm = pa.where(vindue < kendt_til, prog)  # kendt pris, ellers prognose
            b = [(dl, kwh)]
            straks = lav_plan(pm, start, b, effekt, "straks")
            bedst = lav_plan(pm, start, b, effekt, "billigst")
            facit = lav_plan(pa, start, b, effekt, "billigst")
            forv = pris_for_plan(straks, pm) - pris_for_plan(bedst, pm)
            venter = forv >= min_bes
            raekker[h].append((pris_for_plan(straks, pa),
                               pris_for_plan(bedst if venter else straks, pa),
                               pris_for_plan(facit, pa), venter))

    print(f"\nKroner-backtest: {kwh:g} kWh skal være klar kl. {klar}, beslutning kl. {beslut_tid}, "
          f"hver dag de seneste {dage} dage.")
    print(f"Anbefalingen følger planen kun, hvis forventet besparelse er mindst {min_bes:g} kr.")
    print(f"{'Klar om':<10}{'Dage':>5}{'Straks':>9}{'Råd':>9}{'Perfekt':>9}{'Spar':>8}{'Af mulig':>10}"
          f"{'Ventede':>9}{'Dyrere':>8}")
    for h, rs in raekker.items():
        navn = f"{h} dag" if h == 1 else f"{h} dage"
        if not rs:
            print(f"{navn:<10}{0:>5}  (ingen dage kunne simuleres)")
            continue
        tal = np.array([r[:3] for r in rs])
        s, r_, p = tal.sum(axis=0)
        mulig = s - p
        andel = f"{(s - r_) / mulig:.0%}" if mulig > 1e-9 else "-"
        venter = sum(r[3] for r in rs)
        dyrere = int(np.sum(tal[:, 1] > tal[:, 0] + 1e-9))
        print(f"{navn:<10}{len(rs):>5}{s:>9.0f}{r_:>9.0f}{p:>9.0f}{s - r_:>8.0f}{andel:>10}"
              f"{venter:>9}{dyrere:>8}")
    print("Kolonner: kr samlet over perioden. Straks = lad med det samme. Råd = følg modellen. "
          "Perfekt = kender facit (øvre grænse).")
    print("Spar = Straks - Råd. Af mulig = andel af den mulige besparelse, modellen fanger. "
          "Ventede = dage hvor rådet var at vente. Dyrere = dage hvor rådet blev dyrere end straks.")
    print("OBS: Testen bruger det faktiske vejr, ikke vejrprognoser, så den er lidt for optimistisk, "
          "især for 2-3 dage frem.")


# ----------------------------------------------------------------------------
# LADEPLAN
# ----------------------------------------------------------------------------
def samlet_pris(spot, tillaeg=None):
    if tillaeg is not None:  # rigtige tariffer fra Energi Data Service
        return (spot + tillaeg.reindex(spot.index)) * MOMS
    timer = spot.index.tz_convert(TZ).hour
    tarif = np.array([TARIF_PR_TIME[h] for h in timer])
    return (spot + tarif + EKSTRA_PR_KWH) * MOMS


def lav_plan(pris, start, behov, effekt, strategi):
    """strategi: 'billigst' eller 'straks'. Returnerer kWh pr. time (Series)."""
    brugt = pd.Series(0.0, index=pris.index)
    for deadline, kwh in sorted(behov):
        vindue = pris[(pris.index >= start) & (pris.index < deadline)]
        raekkefoelge = vindue.sort_values().index if strategi == "billigst" else vindue.index
        rest = kwh
        for ts in raekkefoelge:
            tag = min(effekt - brugt[ts], rest)
            if tag <= 0:
                continue
            brugt[ts] += tag
            rest -= tag
            if rest <= 1e-9:
                break
        if rest > 1e-9:
            lokal = deadline.tz_convert(TZ).strftime("%d/%m %H:%M")
            sys.exit(f"Umuligt: {kwh} kWh kan ikke nås inden {lokal} med {effekt} kW.")
    return brugt


def pris_for_plan(brugt, pris):
    return float((brugt * pris).sum())


# ----------------------------------------------------------------------------
# MAIN
# ----------------------------------------------------------------------------
EKSPORT_TIMER = 100   # timer frem fra nuværende hele time (4 dage + lidt luft)


def energinet_vektor(df, lokal):
    """Sum af Energinets systemtarif, nettarif og elafgift for hver time (kr/kWh ekskl. moms)."""
    total = np.zeros(len(lokal))
    for navn_, k in ENERGINET_KODER.items():
        e = df[df["ChargeTypeCode"] == k]
        if (e["GLN_Number"] == ENERGINET_GLN).any():
            e = e[e["GLN_Number"] == ENERGINET_GLN]
        v = pris_paa(e, lokal)[0] if len(e) else np.full(len(lokal), np.nan)
        if np.isnan(v).any():
            print(f"Advarsel: {navn_} mangler for nogle timer, bruger reserveværdi {RESERVE[navn_]:.3f}.")
            v = np.where(np.isnan(v), RESERVE[navn_], v)
        total += v
    return total


def afrund(arr, nd=4):
    return [None if pd.isna(v) else round(float(v), nd) for v in arr]


# ----------------------------------------------------------------------------
# MODEL 2 (bruges af appen): forudsigelse pr. antal dage efter de kendte priser
# ----------------------------------------------------------------------------
# Hver time forudsiges med information, der var kendt ved udgangen af sidste kendte dag, og modellen får at vide
# hvor mange dage (j) der er mellem dem. Det giver bedre niveau (prisniveau de seneste uger), vejret i nabolandene
# og helligdage. To modeller (pris, og pris relativt til niveauet) midles.
JS = (1, 2, 3, 4)


def helligdag(lokal):
    """0 = almindelig dag, 1 = helligdag, 0.5 = halv helligdag (juleaften, nytårsaften, grundlovsdag)."""
    from dateutil.easter import easter
    dato = pd.Series(lokal.normalize().tz_localize(None), index=range(len(lokal)))
    ud = np.zeros(len(lokal))
    for aar in sorted(set(dato.dt.year)):
        p = pd.Timestamp(easter(aar))
        dage = [pd.Timestamp(aar, 1, 1), pd.Timestamp(aar, 12, 25), pd.Timestamp(aar, 12, 26)]
        dage += [p + pd.Timedelta(days=d) for d in (-3, -2, 0, 1, 39, 49, 50)]
        if aar <= 2023:
            dage.append(p + pd.Timedelta(days=26))      # Store Bededag
        for d in dage:
            ud[(dato == d).to_numpy()] = 1.0
        for d in (pd.Timestamp(aar, 12, 24), pd.Timestamp(aar, 12, 31), pd.Timestamp(aar, 6, 5)):
            m = (dato == d).to_numpy()
            ud[m] = np.maximum(ud[m], 0.5)
    return ud


def vejr_afledt(base):
    """Vejr over hele døgn og flere døgn (også fremad i tid, da prognosen kendes), samt stille og mørke perioder."""
    ny = {}
    for c in ("vind", "w_hav", "w_de", "w_se", "sol", "s_de", "temp"):
        if c not in base:
            continue
        v = base[c]
        ny[c + "_c24"] = v.rolling(24, center=True, min_periods=12).mean()
        ny[c + "_c72"] = v.rolling(72, center=True, min_periods=24).mean()
        if c in ("vind", "w_hav", "w_de"):
            ny[c + "_min24"] = v.rolling(24, center=True, min_periods=12).min()
    if "w_de" in base and "w_hav" in base:
        stille = ((base["w_de"] < 4) & (base["w_hav"] < 4)).astype(float)
        ny["stille_c48"] = stille.rolling(48, center=True, min_periods=24).mean()
        if "s_de" in base:
            moerk = ((base["s_de"] < 50) & (base["w_de"] < 4)).astype(float)
            ny["moerk_stille_c24"] = moerk.rolling(24, center=True, min_periods=12).mean()
    if "temp_c24" in ny:
        ny["varmebehov_c24"] = (15 - ny["temp_c24"]).clip(lower=0)
    return pd.DataFrame(ny, index=base.index)


def lav_features2(df, ekstra=None, udvidet=True, nabo=None, gas=None):
    """Én række pr. (time, j). df: UTC-indeks med pris (NaN i fremtiden), temp, vind, sol."""
    df, X0 = lav_features(df)
    base = X0.drop(columns=[c for c in X0.columns if c.startswith("pris_")])
    lokal = base.index.tz_convert(TZ)
    base["helligdag"] = helligdag(lokal)
    if ekstra is not None:
        for c in ekstra.columns:
            base[c] = ekstra[c].reindex(base.index).to_numpy()
    if udvidet:
        base = base.join(vejr_afledt(base))
    p = df["pris"]
    M = {w: p.rolling(w, min_periods=max(6, w // 4)).mean() for w in (24, 72, 168, 336, 720)}
    sd = p.rolling(168, min_periods=48).std()
    timer = lokal.hour.to_numpy()
    naboer = {}
    if nabo is not None:
        full = pd.date_range(base.index.min(), base.index.max(), freq="h")
        for n in nabo.columns:
            pn = nabo[n].reindex(full)
            naboer[n] = (pn.rolling(24, min_periods=12).mean(), pn.rolling(168, min_periods=48).mean(), pn)
    gh = None
    if gas is not None:
        full = pd.date_range(base.index.min(), base.index.max(), freq="h")
        gh = gas.reindex(gas.index.union(full)).ffill().reindex(full)
        gtrend = (gh.rolling(168, min_periods=24).mean(), gh.rolling(720, min_periods=100).mean())
    dele = []
    for j in JS:
        o = (lokal.normalize() - pd.DateOffset(days=j - 1)).tz_convert("UTC")   # første time, der ikke var kendt
        sidste = o - pd.Timedelta(hours=1)
        Xj = base.copy()
        Xj["j"] = j
        for w, v in M.items():
            Xj[f"niv{w}"] = v.reindex(sidste).to_numpy()
        Xj["std168"] = sd.reindex(sidste).to_numpy()
        Xj["sidste_dag_time"] = p.reindex(o - pd.Timedelta(hours=24) + pd.to_timedelta(timer, unit="h")).to_numpy()
        Xj["lag168"] = p.shift(168).to_numpy()
        if gh is not None:
            Xj["ttf"] = gh.reindex(sidste).to_numpy()
            Xj["ttf_7d"] = gtrend[0].reindex(sidste).to_numpy()
            Xj["ttf_30d"] = gtrend[1].reindex(sidste).to_numpy()
            Xj["ttf_foer_pris"] = Xj["ttf"] - Xj["ttf_30d"]
        for n, (m24, m168, pn) in naboer.items():
            Xj[f"{n}_niv24"] = m24.reindex(sidste).to_numpy()
            Xj[f"{n}_niv168"] = m168.reindex(sidste).to_numpy()
            Xj[f"{n}_sidste_dag_time"] = pn.reindex(o - pd.Timedelta(hours=24) + pd.to_timedelta(timer, unit="h")).to_numpy()
        dele.append(Xj)
    return df, pd.concat(dele)


def traen2(X, y, vaegt=None):
    """Model B: pris. Model C: pris minus prisniveauet de seneste 7 dage."""
    lvl = X["niv168"].to_numpy()
    ok = ~np.isnan(lvl)
    return {"B": traen(X, y, vaegt),
            "C": traen(X[ok], y[ok] - lvl[ok], None if vaegt is None else vaegt[ok])}


def forudsig2(m, X):
    def raa(modeller):
        return np.column_stack([modeller[n].predict(X) for n in ("lav", "median", "hoej")])
    pB = raa(m["B"])
    lvl = X["niv168"].to_numpy()
    pC = raa(m["C"]) + lvl[:, None]
    pC = np.where(np.isnan(lvl)[:, None], pB, pC)
    P = np.sort((pB + pC) / 2, axis=1)
    return pd.DataFrame(P, index=X.index, columns=["lav", "median", "hoej"])


def kalibrering2(m, Xcal, ycal):
    """Bias og intervalkorrektion pr. j, målt på nyere data modellen ikke er trænet på."""
    ycal = np.asarray(ycal, dtype=float)
    p = forudsig2(m, Xcal)
    jj = Xcal["j"].to_numpy()
    ud = {}
    for j in sorted(set(jj)):
        mk = jj == j
        pj, yj = p[mk], ycal[mk]
        bias = float(np.median(yj - pj["median"].to_numpy()))
        pj = pj + bias
        niveau = min(1.0, 0.8 * (1 + 1 / len(yj)))
        ud[int(j)] = {"bias": bias,
                      "q_lav": float(np.quantile(pj["lav"].to_numpy() - yj, niveau)),
                      "q_hoej": float(np.quantile(yj - pj["hoej"].to_numpy(), niveau))}
    return ud


def anvend_kalibrering2(p, jj, k):
    out = p.copy()
    bias = np.array([k.get(int(j), k[max(k)])["bias"] for j in jj])
    ql = np.array([k.get(int(j), k[max(k)])["q_lav"] for j in jj])
    qh = np.array([k.get(int(j), k[max(k)])["q_hoej"] for j in jj])
    out["median"] = p["median"].to_numpy() + bias
    out["lav"] = np.minimum(p["lav"].to_numpy() + bias - ql, out["median"])
    out["hoej"] = np.maximum(p["hoej"].to_numpy() + bias + qh, out["median"])
    return out


def byg_prognose(df, Xs, halvering, kalibrer, start, timer):
    """Prognose pr. time fra `start` (UTC). Kendte priser erstatter prognosen."""
    y = df["pris"].reindex(Xs.index).to_numpy()
    tid = Xs.index
    kendt = ~np.isnan(y)
    sidste = df["pris"].dropna().index.max()
    korr = None
    if kalibrer:
        calstart = sidste - pd.Timedelta(days=KALIBRERING_DAGE)
        tr1, cal = kendt & (tid < calstart), kendt & (tid >= calstart)
        m1 = traen2(Xs[tr1], y[tr1], vaegte(tid[tr1], halvering))
        korr = kalibrering2(m1, Xs[cal], y[cal])
    modeller = traen2(Xs[kendt], y[kendt], vaegte(tid[kendt], halvering))
    idx = pd.date_range(start, periods=timer, freq="h")
    # j = antal dage efter sidste kendte dag
    dage = (idx.tz_convert(TZ).normalize() - sidste.tz_convert(TZ).normalize()) / pd.Timedelta(days=1)
    jl = np.clip(np.round(np.asarray(dage, dtype=float)).astype(int), 1, max(JS))
    dele = [Xs[Xs["j"] == jv].reindex(idx[jl == jv]) for jv in sorted(set(jl))]
    Xf = pd.concat(dele).reindex(idx)
    pred = forudsig2(modeller, Xf)
    if korr:
        pred = anvend_kalibrering2(pred, jl, korr)
    er = df["pris"].reindex(idx).notna()
    for k in ("lav", "median", "hoej"):
        pred.loc[er, k] = df["pris"].reindex(idx)[er]
    pred["kendt"] = er.astype(int)
    return pred, korr, df["pris"]


def koer_backtest2(df, Xs, dage, halvering, kalibrer):
    """Som koer_backtest, men for model 2. Tester dag 2-4 efter kendte priser (j = 1-3)."""
    y = df["pris"].reindex(Xs.index).to_numpy()
    tid, jj = Xs.index, Xs["j"].to_numpy()
    kendt = ~np.isnan(y)
    cut = df["pris"].dropna().index.max() - pd.Timedelta(days=dage)
    calstart = cut - pd.Timedelta(days=KALIBRERING_DAGE)
    tr, cal = kendt & (tid < calstart), kendt & (tid >= calstart) & (tid < cut)
    te = kendt & (tid >= cut) & (jj <= 3)
    k = None
    if kalibrer:
        m1 = traen2(Xs[tr], y[tr], vaegte(tid[tr], halvering))
        k = kalibrering2(m1, Xs[cal], y[cal])
    ald = tr | cal
    m2 = traen2(Xs[ald], y[ald], vaegte(tid[ald], halvering))
    raa = forudsig2(m2, Xs[te])
    kal = anvend_kalibrering2(raa, jj[te], k) if k else None
    yt = y[te]
    base = Xs["lag168"].to_numpy()[te]
    ok = ~np.isnan(base)
    p = kal if k else raa
    return {"raa": maal(raa, yt), "kal": maal(kal, yt) if k else None,
            "mae_base": float(np.mean(np.abs(base[ok] - yt[ok]))), "korr": k, "kal_p": p, "yt": yt,
            "j": jj[te], "tid": tid[te],
            "mae_j": {int(j): float(np.mean(np.abs(p["median"].to_numpy()[jj[te] == j] - yt[jj[te] == j])))
                      for j in sorted(set(jj[te]))}}


def backtest2(df, Xs, dage=60, halvering=HALVERING_DAGE, kalibrer=True):
    r = koer_backtest2(df, Xs, dage, halvering, kalibrer)

    def linje(navn, m):
        print(f"  {navn:<16} MAE {m['mae']:.3f} | bias {m['bias']:+.3f} | "
              f"dækning {m['daekning']:.0%} | pris under interval {m['under']:.0%}, over {m['over']:.0%}")

    print(f"\nBacktest, model 2 (sidste {dage} dage, datavægt-halvering {halvering} dage, dag 2-4 efter kendte priser):")
    print(f"  MAE baseline:    {r['mae_base']:.3f} kr/kWh (samme time sidste uge)")
    linje("Uden kalibrering", r["raa"])
    if r["kal"]:
        linje("Kalibreret", r["kal"])
        print("  Fejl pr. dag efter kendte priser: " + ", ".join(f"dag {j + 1}: {v:.3f}" for j, v in r["mae_j"].items()))
    print("  Ideel dækning er ca. 60 %, og 'under' og 'over' bør hver ligge omkring 20 %.")


def backtest_data(df, Xs, halvering, kalibrer, dage=60):
    """Backtest som data til webappen: målinger, dækning pr. uge og faktisk mod forudsagt pris."""
    r = koer_backtest2(df, Xs, dage, halvering, kalibrer)
    rd = lambda v, n=4: None if v is None or not np.isfinite(v) else round(float(v), n)
    p, yt, jj = r["kal_p"], r["yt"], r["j"]
    mk = jj == 2          # kurverne viser dag 3 efter kendte priser (midt i intervallet), én række pr. time
    sam = pd.DataFrame({"faktisk": yt[mk], "median": p["median"].to_numpy()[mk], "lav": p["lav"].to_numpy()[mk],
                        "hoej": p["hoej"].to_numpy()[mk]}, index=r["tid"][mk]).dropna()
    lokal = sam.copy()
    lokal.index = lokal.index.tz_convert(TZ)
    dag = lokal.resample("D").mean().dropna()
    inde = pd.Series(((p["lav"].to_numpy() <= yt) & (yt <= p["hoej"].to_numpy())).astype(float), index=r["tid"])
    inde.index = inde.index.tz_convert(TZ)
    uge = inde.resample("W-MON", label="left", closed="left").agg(["mean", "count"])
    uge = uge[uge["count"] >= 72]
    sidste = sam.iloc[-168:]
    k = r["korr"]
    return {
        "model": 2, "dage": dage, "halvering": halvering, "kalibreret": bool(kalibrer),
        "fra": sam.index[0].strftime("%Y-%m-%dT%H:%M:%SZ"), "til": sam.index[-1].strftime("%Y-%m-%dT%H:%M:%SZ"),
        "timer": int(len(sam)), "mae_base": rd(r["mae_base"]),
        "uden": {a: rd(b) for a, b in r["raa"].items()},
        "med": {a: rd(b) for a, b in r["kal"].items()} if r["kal"] else None,
        "pr_dag": {str(j + 1): rd(v) for j, v in r["mae_j"].items()},
        "korrektion": {str(j + 1): {a: rd(b) for a, b in v.items()} for j, v in k.items() if j <= 3} if k else None,
        "uger": [{"fra": i.strftime("%Y-%m-%d"), "daekning": rd(v["mean"])} for i, v in uge.iterrows()],
        "dagligt": {"fra": dag.index[0].strftime("%Y-%m-%d"),
                    **{c: afrund(dag[c]) for c in ("faktisk", "median", "lav", "hoej")}},
        "sidste_uge": {"fra": sidste.index[0].strftime("%Y-%m-%dT%H:%M:%SZ"),
                       **{c: afrund(sidste[c]) for c in ("faktisk", "median", "lav", "hoej")}},
    }


def eksport(mappe, refresh, halvering, kalibrer):
    """Skriver prognose.json og tariffer.json, som webappen læser."""
    global OMRAADE
    mappe = Path(mappe)
    mappe.mkdir(parents=True, exist_ok=True)
    nu = pd.Timestamp.now(tz="UTC")
    start = nu.floor("h")
    genereret = nu.strftime("%Y-%m-%dT%H:%M:%SZ")
    fra = start.strftime("%Y-%m-%dT%H:%M:%SZ")

    vejr = hent_vejr(refresh)
    ekstra = hent_ekstra_vejr(refresh)
    omraader, tests = {}, {}
    for omr in ("DK1", "DK2"):
        OMRAADE = omr
        print(f"\n=== Prognose for {omr} ===")
        priser = hent_priser(refresh)
        df, Xs = lav_features2(vejr.join(priser.rename("pris"), how="outer"), ekstra)
        pred, korr, y = byg_prognose(df, Xs, halvering, kalibrer, start, EKSPORT_TIMER)
        try:
            tests[omr] = backtest_data(df, Xs, halvering, kalibrer)
        except Exception as e:      # en fejl i testen må ikke stoppe prognosen
            print(f"Backtest for {omr} sprunget over: {type(e).__name__}: {e}")
        hidx = pd.date_range(start - pd.Timedelta(days=21), start - pd.Timedelta(hours=1), freq="h")
        hist = y.reindex(hidx)
        omraader[omr] = {
            "lav": afrund(pred["lav"]), "median": afrund(pred["median"]), "hoej": afrund(pred["hoej"]),
            "kendt": [int(v) for v in pred["kendt"]],
            "hist_fra": hidx[0].strftime("%Y-%m-%dT%H:%M:%SZ"), "hist": afrund(hist),
            "kalibrering": {str(j): {k: round(v, 4) for k, v in kv.items()} for j, kv in korr.items()} if korr else None,
        }
    prog = {"version": 1, "model": 2, "demo": False, "genereret": genereret, "fra": fra, "timer": EKSPORT_TIMER,
            "enhed": "kr/kWh, spotpris uden tariffer, afgifter og moms", "omraader": omraader}
    (mappe / "prognose.json").write_text(json.dumps(prog, separators=(",", ":")), encoding="utf-8")

    if tests:
        bt = {"version": 1, "genereret": genereret, "enhed": "kr/kWh, spotpris uden tariffer, afgifter og moms", "omraader": tests}
        (mappe / "backtest.json").write_text(json.dumps(bt, separators=(",", ":")), encoding="utf-8")

    print("\n=== Tariffer ===")
    tdf = hent_tariffer(refresh)
    idx = pd.date_range(start, periods=EKSPORT_TIMER, freq="h")
    lokal = idx.tz_convert(TZ).tz_localize(None)
    net, sprunget = [], []
    for ejer in netselskaber(tdf):
        rk = vaelg_nettarif_raekker(tdf, ejer, None)
        v, brugte = pris_paa(rk, lokal) if len(rk) else (np.full(len(lokal), np.nan), set())
        if np.isnan(v).any() or float(np.nanmax(v)) < 0.02:
            sprunget.append(ejer)
            continue
        kode, note = sorted(brugte)[0] if brugte else ("", "")
        net.append({"navn": ejer, "kode": kode, "note": note, "pris": afrund(v)})
    if sprunget:
        print("Sprunget over (ingen brugbar nettarif fundet): " + "; ".join(sprunget))
    tar = {"version": 1, "demo": False, "genereret": genereret, "fra": fra, "timer": EKSPORT_TIMER,
           "enhed": "kr/kWh ekskl. moms", "energinet": afrund(energinet_vektor(tdf, lokal)),
           "netselskaber": net}
    (mappe / "tariffer.json").write_text(json.dumps(tar, separators=(",", ":")), encoding="utf-8")
    print(f"Skrev {len(net)} netselskaber og prognose for DK1 og DK2 til {mappe}/")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--eksport", metavar="MAPPE",
                    help="skriv prognose.json og tariffer.json (til webappen) og afslut")
    ap.add_argument("--behov", action="append",
                    help='"YYYY-MM-DD HH:MM=kWh", fx "2026-11-23 07:00=25". Kan gentages.')
    ap.add_argument("--netselskaber", action="store_true",
                    help="vis liste over netselskaber (og afslut)")
    ap.add_argument("--netselskab", help="navn (eller del af navn) eller nummer fra listen")
    ap.add_argument("--vis-tariffer", action="store_true",
                    help="vis netselskabets tariffer til kontrol (kræver --netselskab)")
    ap.add_argument("--tarifkode", help="vælg en bestemt nettarif-kode (se --vis-tariffer)")
    ap.add_argument("--tillaeg", type=float, default=0.0,
                    help="leverandørens tillæg i kr/kWh ekskl. moms (default 0)")
    ap.add_argument("--effekt", type=float, default=11.0)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--backtest", action="store_true")
    ap.add_argument("--sammenlign", action="store_true",
                    help="backtest med forskellige vægtninger af nyere data")
    ap.add_argument("--halvering", type=float, default=HALVERING_DAGE,
                    help="halveringstid i dage for datavægt (0 = ens vægt)")
    ap.add_argument("--ingen-kalibrering", action="store_true")
    ap.add_argument("--min-besparelse", type=float, default=MIN_BESPARELSE_KR,
                    help="mindste forventede besparelse (kr) før der anbefales at vente")
    ap.add_argument("--backtest-dage", type=int, default=60, help="antal dage i backtest")
    ap.add_argument("--kroner-backtest", action="store_true",
                    help="simulér dit ladebehov hver dag og se besparelsen i kroner")
    ap.add_argument("--sim-kwh", type=float, default=25.0, help="kWh der skal lades pr. behov")
    ap.add_argument("--sim-klar", default="07:00", help="klar-tidspunkt, fx 07:00")
    ap.add_argument("--sim-tid", default="22:00", help="tidspunkt du beslutter dig, fx 22:00")
    ap.add_argument("--sim-dage", default="1,2,3",
                    help="hvor mange dage frem klar-tidspunktet ligger, fx 1,2,3")
    a = ap.parse_args()

    if a.eksport:
        eksport(a.eksport, a.refresh, a.halvering, not a.ingen_kalibrering)
        return

    if a.netselskaber or a.vis_tariffer:
        tarif_df = hent_tariffer(a.refresh)
        if a.netselskaber:
            print("\nNetselskaber (brug navn eller nummer med --netselskab):")
            for i, n in enumerate(netselskaber(tarif_df), 1):
                print(f"  {i:>2}. {n}")
        if a.vis_tariffer:
            if not a.netselskab:
                ap.error("--vis-tariffer kræver --netselskab")
            vis_tariffer(tarif_df, a.netselskab)
        return
    if not (a.behov or a.kroner_backtest or a.backtest or a.sammenlign):
        ap.error("--behov mangler (fx --behov \"2026-11-23 07:00=25\")")

    behov = []
    for b in (a.behov or []):
        tid, kwh = b.split("=")
        ts = pd.Timestamp(tid.strip()).tz_localize(TZ).tz_convert("UTC")
        behov.append((ts, float(kwh)))

    print("Henter priser og vejr ...")
    priser = hent_priser(a.refresh)
    vejr = hent_vejr(a.refresh)
    df = vejr.join(priser.rename("pris"), how="outer")
    ekstra = hent_ekstra_vejr(a.refresh)
    df2, Xs = lav_features2(df, ekstra)

    kalibrer = not a.ingen_kalibrering
    if a.sammenlign:
        df1, X1 = lav_features(df)
        sammenlign(df1, X1, dage=a.backtest_dage)
    if a.backtest:
        backtest2(df2, Xs, dage=a.backtest_dage, halvering=a.halvering, kalibrer=kalibrer)
    if a.kroner_backtest:
        tarif_df = hent_tariffer(a.refresh) if a.netselskab else None
        fn = ((lambda idx: lav_tillaeg(tarif_df, a.netselskab, idx, a.tarifkode, a.tillaeg))
              if a.netselskab else None)
        kroner_backtest(df2, Xs, fn, a.backtest_dage, a.halvering, kalibrer, a.sim_kwh, a.effekt,
                        a.sim_klar, a.sim_tid, [int(v) for v in a.sim_dage.split(",")], a.min_besparelse)

    if not behov:
        return

    y = df2["pris"]
    nu = pd.Timestamp.now(tz="UTC")
    start = nu.ceil("h")
    slut = min(start + pd.Timedelta(days=HORISONT_DAGE), df2.index.max())
    timer = int((slut - start) / pd.Timedelta(hours=1)) + 1
    pred, korr, _ = byg_prognose(df2, Xs, a.halvering, kalibrer, start, timer)
    pred = pred.drop(columns=["kendt"])
    pred["kilde"] = "forudsagt"
    kendt = y.reindex(pred.index)
    er_kendt = kendt.notna()
    for k in ("lav", "median", "hoej"):
        pred.loc[er_kendt, k] = kendt[er_kendt]
    pred.loc[er_kendt, "kilde"] = "kendt"

    if max(d for d, _ in behov) > pred.index.max() + pd.Timedelta(hours=1):
        sys.exit(f"Et klar-tidspunkt ligger uden for {HORISONT_DAGE}-dages prognosen.")

    tillaeg = None
    if a.netselskab:
        tillaeg = lav_tillaeg(hent_tariffer(a.refresh), a.netselskab, pred.index, a.tarifkode, a.tillaeg)
    tot = {k: samlet_pris(pred[k], tillaeg) for k in ("lav", "median", "hoej")}
    plan_straks = lav_plan(tot["median"], start, behov, a.effekt, "straks")
    plan_bedst = lav_plan(tot["median"], start, behov, a.effekt, "billigst")

    def omk(plan, k):
        return pris_for_plan(plan, tot[k])

    straks = omk(plan_straks, "median")
    bedst = omk(plan_bedst, "median")
    # Samme plan vurderet i et billigt/dyrt scenarie, så du ser usikkerheden
    bes_lav = omk(plan_straks, "lav") - omk(plan_bedst, "lav")
    bes_hoej = omk(plan_straks, "hoej") - omk(plan_bedst, "hoej")
    besparelse = straks - bedst

    print("\n=== Resultat ===")
    print(f"Lad straks:        {straks:7.1f} kr")
    print(f"Optimeret plan:    {bedst:7.1f} kr")
    print(f"Forventet besparelse: {besparelse:.1f} kr (usikkerhed: {min(bes_lav, bes_hoej):.1f} til {max(bes_lav, bes_hoej):.1f} kr)")

    forste = plan_bedst[plan_bedst > 0].index.min()
    forste_txt = forste.tz_convert(TZ).strftime("%a %d/%m kl. %H:%M")
    if forste == start:
        print("\nAnbefaling: START NU - planen starter allerede i næste hele time.")
    elif besparelse < 0.5:
        print("\nAnbefaling: LAD NU (ingen gevinst ved at vente).")
    elif besparelse < a.min_besparelse:
        print(f"\nAnbefaling: MARGINAL GEVINST. Du kan spare ca. {besparelse:.1f} kr ved at starte "
              f"{forste_txt}, hvis du kan bruge en timer. Ellers: lad nu.")
    else:
        print(f"\nAnbefaling: VENT. Første ladetime er {forste.tz_convert(TZ).strftime('%a %d/%m kl. %H:%M')}.")

    print("\nLadeplan (timer med opladning):")
    print(f"{'Tid':<16}{'kWh':>6}{'kr/kWh':>9}  Kilde")
    for ts in plan_bedst[plan_bedst > 0].index:
        print(f"{ts.tz_convert(TZ).strftime('%a %d/%m %H:%M'):<16}{plan_bedst[ts]:>6.1f}"
              f"{tot['median'][ts]:>9.2f}  {pred.loc[ts, 'kilde']}")
    if tillaeg is None:
        print("\nHusk: tariffer/afgifter er PLACEHOLDERS. Vælg dit netselskab med --netselskaber / --netselskab.")
    else:
        print("\nTariffer er hentet fra Energi Data Service. Tjek dem mod din faktura med --vis-tariffer.")


if __name__ == "__main__":
    main()
