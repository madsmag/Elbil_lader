"""Forsøg med at forbedre prisprognosen. Køres af GitHub-handlingen "Forsøg med modellen".

Sammenligner varianter af modellen på de samme testperioder (tre perioder à 30 dage, hver testet på data
modellen ikke har set). Målet er at ramme prisen for dag 2, 3 og 4 efter de kendte priser, som i appen.

  python eksperiment.py [DK1|DK2]
"""
import json
import sys
import time

import numpy as np
import pandas as pd
from dateutil.easter import easter

import elbil_lader as e

TZ = e.TZ
DAGE_TEST = 30
FOLDS = 3
JS = (1, 2, 3)          # j = antal dage efter sidste kendte dag (dag 2, 3 og 4 i appen)


# ---------------------------------------------------------------- hjælp
def helligdag(lokal):
    """0 = almindelig dag, 1 = helligdag, 0.5 = halv helligdag (juleaften, nytårsaften, grundlovsdag)."""
    dato = pd.Series(lokal.normalize().tz_localize(None), index=range(len(lokal)))
    ud = np.zeros(len(lokal))
    for aar in sorted(set(dato.dt.year)):
        p = pd.Timestamp(easter(aar))
        fast = [pd.Timestamp(aar, 1, 1), pd.Timestamp(aar, 12, 25), pd.Timestamp(aar, 12, 26)]
        flyd = [p + pd.Timedelta(days=d) for d in (-3, -2, 0, 1, 39, 49, 50)]
        if aar <= 2023:
            flyd.append(p + pd.Timedelta(days=26))      # Store Bededag
        for d in fast + flyd:
            ud[(dato == d).to_numpy()] = 1.0
        for d in (pd.Timestamp(aar, 12, 24), pd.Timestamp(aar, 12, 31), pd.Timestamp(aar, 6, 5)):
            m = (dato == d).to_numpy()
            ud[m] = np.maximum(ud[m], 0.5)
    return ud


def basis(df):
    """Kalender- og vejrfeatures uden prishistorik."""
    X = e.lav_features(df)[1]
    return X.drop(columns=[c for c in X.columns if c.startswith("pris_")])


def stakket(df, med_helligdag, ekstra=None):
    """Én række pr. (time, j). Prishistorik slutter ved udgangen af dag (mål-dag minus j)."""
    df = df.reindex(pd.date_range(df.index.min(), df.index.max(), freq="h"))
    p = df["pris"]
    base = basis(df)
    lokal = base.index.tz_convert(TZ)
    if med_helligdag:
        base["helligdag"] = helligdag(lokal)
    if ekstra is not None:
        for c in ekstra.columns:
            base[c] = ekstra[c].reindex(base.index).to_numpy()
    M = {w: p.rolling(w, min_periods=max(6, w // 4)).mean() for w in (24, 72, 168, 336, 720)}
    sd = p.rolling(168, min_periods=48).std()
    timer = lokal.hour.to_numpy()
    dele = []
    for j in JS:
        o = (lokal.normalize() - pd.DateOffset(days=j - 1)).tz_convert("UTC")   # første ukendte time
        sidste = o - pd.Timedelta(hours=1)
        Xj = base.copy()
        Xj["j"] = j
        for w, s in M.items():
            Xj[f"niv{w}"] = s.reindex(sidste).to_numpy()
        Xj["std168"] = sd.reindex(sidste).to_numpy()
        Xj["sidste_dag_time"] = p.reindex(o - pd.Timedelta(hours=24) + pd.to_timedelta(timer, unit="h")).to_numpy()
        Xj["lag168"] = p.shift(168).to_numpy()
        dele.append(Xj)
    return pd.concat(dele), p


def traen_median(X, y, vaegt, hurtig=False, alpha=0.5):
    import lightgbm as lgb
    par = dict(objective="quantile", alpha=alpha, n_estimators=400, learning_rate=0.05, num_leaves=31,
               min_child_samples=30, subsample=0.8, subsample_freq=1, colsample_bytree=0.8, verbose=-1)
    if hurtig:      # mere afdæmpet model
        par.update(n_estimators=600, learning_rate=0.03, num_leaves=15, min_child_samples=100, reg_lambda=5.0)
    m = lgb.LGBMRegressor(**par)
    m.fit(X, y, sample_weight=vaegt)
    return m


# ---------------------------------------------------------------- forsøg
def evaluer(navn, X, y_pris, j, tid, niveau_kol, resid, hurtig, cuts, halvering=e.HALVERING_DAGE):
    """X, y_pris, j, tid er lige lange (rækker pr. time og j). Returnerer en resultatrække."""
    fejl = {jj: [] for jj in sorted(set(j))}
    bias, mae_ub = [], []
    for cut in cuts:
        slut = cut + pd.Timedelta(days=DAGE_TEST)
        tr = (tid < cut) & ~np.isnan(y_pris)
        te = (tid >= cut) & (tid < slut) & ~np.isnan(y_pris)
        if resid:
            tr &= ~np.isnan(X[niveau_kol].to_numpy())
        yt = y_pris[tr] - (X[niveau_kol].to_numpy()[tr] if resid else 0)
        w = e.vaegte(pd.DatetimeIndex(tid[tr]), halvering)
        m = traen_median(X[tr], yt, w, hurtig)
        pred = m.predict(X[te])
        if resid:
            lvl = X[niveau_kol].to_numpy()[te]
            pred = pred + np.where(np.isnan(lvl), np.nanmean(lvl), lvl)
        d = pred - y_pris[te]
        for jj in fejl:
            fejl[jj].append(np.mean(np.abs(d[j[te] == jj])))
        bias.append(np.mean(d))
        mae_ub.append(np.mean(np.abs(d - np.mean(d))))
    r = {"navn": navn, **{f"j{jj}": float(np.mean(v)) for jj, v in fejl.items()}}
    r["gns"] = float(np.mean([r[f"j{jj}"] for jj in fejl]))
    r["bias"] = float(np.mean(bias))
    r["bias_pr_periode"] = [round(float(b), 3) for b in bias]
    r["mae_uden_bias"] = float(np.mean(mae_ub))
    return r



EKSTRA_PUNKTER = {"anholt": (56.6, 11.2), "hornsrev": (55.5, 7.9), "kriegers": (55.0, 12.9), "de_nord": (54.0, 9.0),
                  "de_balt": (54.2, 12.1), "de_midt": (51.5, 10.0), "se_syd": (56.2, 13.5)}


def hent_ekstra_vejr():
    """Vind (100 m) og sol ved havvindmølleparker, Nordtyskland og Sydsverige. Priserne følger også disse områder."""
    idag = pd.Timestamp.now(tz="UTC").normalize()
    start = (idag - pd.Timedelta(days=e.HISTORIK_DAGE)).strftime("%Y-%m-%d")
    slut = (idag - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
    kol = {}
    for navn, (lat, lon) in EKSTRA_PUNKTER.items():
        basis_p = {"latitude": lat, "longitude": lon, "hourly": "wind_speed_100m,shortwave_radiation",
                   "timezone": "UTC", "wind_speed_unit": "ms"}
        a = e.hent_med_genforsoeg("https://archive-api.open-meteo.com/v1/archive",
                                  {**basis_p, "start_date": start, "end_date": slut}, timeout=120, kilde="Open-Meteo")
        f = e.hent_med_genforsoeg("https://api.open-meteo.com/v1/forecast",
                                  {**basis_p, "past_days": 10, "forecast_days": 7}, timeout=120, kilde="Open-Meteo")
        dfs = []
        for r in (a, f):
            d = pd.DataFrame(r.json()["hourly"])
            d["time"] = pd.to_datetime(d["time"], utc=True)
            dfs.append(d.set_index("time"))
        d = dfs[0].combine_first(dfs[1])
        kol["w_" + navn] = d["wind_speed_100m"]
        kol["s_" + navn] = d["shortwave_radiation"]
    v = pd.DataFrame(kol).sort_index()
    ud = pd.DataFrame(index=v.index)
    ud["w_hav"] = v[["w_anholt", "w_hornsrev", "w_kriegers"]].mean(axis=1)
    ud["w_de"] = v[["w_de_nord", "w_de_balt", "w_de_midt"]].mean(axis=1)
    ud["w_se"] = v["w_se_syd"]
    ud["s_de"] = v["s_de_midt"]
    ud["w_hav_24t"] = ud["w_hav"].rolling(24, min_periods=12).mean()
    ud["w_de_24t"] = ud["w_de"].rolling(24, min_periods=12).mean()
    return ud


def koer(X, y_pris, tid, niveau_kol, resid, cuts, halvering=e.HALVERING_DAGE):
    """Træner pr. testperiode (som i appen: først en model til at måle bias på de 30 dage før, så den endelige).
    Returnerer pr. periode: rå forudsigelse, bias målt på de forudgående 30 dage (pr. j), og masker."""
    ud = []
    jj = X["j"].to_numpy() if "j" in X else np.zeros(len(X), dtype=int)
    lvl = X[niveau_kol].to_numpy() if resid else np.zeros(len(X))
    for cut in cuts:
        slut = cut + pd.Timedelta(days=DAGE_TEST)
        calstart = cut - pd.Timedelta(days=e.KALIBRERING_DAGE)
        ok = ~np.isnan(y_pris)
        if resid:
            ok &= ~np.isnan(lvl)
        res = {}
        for navn, (a, b) in (("kal", (None, calstart)), ("slut", (None, cut))):
            tr = (tid < b) & ok
            m = traen_median(X[tr], y_pris[tr] - lvl[tr], e.vaegte(pd.DatetimeIndex(tid[tr]), halvering))
            res[navn] = m
        te = (tid >= cut) & (tid < slut) & ~np.isnan(y_pris)
        cal = (tid >= calstart) & (tid < cut) & ok
        tillaeg = lambda p, mask: p + (np.where(np.isnan(lvl[mask]), np.nanmean(lvl[mask]), lvl[mask]) if resid else 0)
        p_te = tillaeg(res["slut"].predict(X[te]), te)
        p_cal = tillaeg(res["kal"].predict(X[cal]), cal)
        bias = {int(k): float(np.median(y_pris[cal][jj[cal] == k] - p_cal[jj[cal] == k])) for k in sorted(set(jj))}
        ud.append({"te": te, "p": p_te, "bias": bias})
    return ud


def metrik(navn, res, y_pris, tid, jj):
    """Samlet mål over testperioderne. Alle fejl i kr/kWh."""
    lokal_dato = np.asarray(tid.tz_convert(TZ).date)
    r = {"navn": navn}
    gem = {k: [] for k in ("mae", "mae_kal", "bias_kal", "form", "niveau")}
    for f in res:
        te, p = f["te"], f["p"]
        y, j, dag = y_pris[te], jj[te], lokal_dato[te]
        pk = p + np.array([f["bias"].get(int(k), 0.0) for k in j])
        gem["mae"].append(np.mean(np.abs(p - y)))
        gem["mae_kal"].append(np.mean(np.abs(pk - y)))
        gem["bias_kal"].append(np.mean(pk - y))
        df = pd.DataFrame({"y": y, "p": pk, "j": j, "d": dag})
        g = df.groupby(["j", "d"])
        full = g["y"].transform("size") >= 23
        df = df[full]
        g = df.groupby(["j", "d"])
        gem["form"].append(np.mean(np.abs((df["p"] - g["p"].transform("mean")) - (df["y"] - g["y"].transform("mean")))))
        gem["niveau"].append(np.mean(np.abs(g["p"].mean() - g["y"].mean())))
        for k in sorted(set(j)):
            gem.setdefault(f"mae_kal_j{k}", []).append(np.mean(np.abs((pk - y)[j == k])))
    for k, v in gem.items():
        r[k] = float(np.mean(v))
    return r


def ensemble(res_liste):
    ud = []
    for fs in zip(*res_liste):
        ud.append({"te": fs[0]["te"], "p": np.mean([f["p"] for f in fs], axis=0),
                   "bias": {k: float(np.mean([f["bias"][k] for f in fs])) for k in fs[0]["bias"]}})
    return ud


def prob_forecasts():
    """Tjekker om Energinets vind- og solprognoser kan hentes, så vi kan bruge dem næste gang."""
    print("\n=== Probe: Energinets prognoser for vind og sol (Forecasts_Hour) ===")
    try:
        r = e.hent_med_genforsoeg("https://api.energidataservice.dk/dataset/Forecasts_Hour",
                                  {"limit": 6, "sort": "HourUTC desc",
                                   "filter": json.dumps({"PriceArea": [e.OMRAADE]})}, forsoeg=2)
        rec = r.json().get("records", [])
        print("seneste rækker:", json.dumps(rec[:6], ensure_ascii=False)[:900])
        r2 = e.hent_med_genforsoeg("https://api.energidataservice.dk/dataset/Forecasts_Hour",
                                   {"limit": 3, "sort": "HourUTC asc", "start": "2023-01-01T00:00",
                                    "filter": json.dumps({"PriceArea": [e.OMRAADE]})}, forsoeg=2)
        print("ældste fra 2023:", json.dumps(r2.json().get("records", [])[:3], ensure_ascii=False)[:600])
    except BaseException as ex:       # sys.exit fra hent_med_genforsoeg skal ikke stoppe forsøget
        print("Kunne ikke hente:", type(ex).__name__, ex)


def main():
    if len(sys.argv) > 1:
        e.OMRAADE = sys.argv[1]
    print(f"Forsøg for {e.OMRAADE}")
    t0 = time.time()
    vejr = e.hent_vejr(True)
    priser = e.hent_priser(True)
    df = vejr.join(priser.rename("pris"), how="outer")
    df = df.reindex(pd.date_range(df.index.min(), df.index.max(), freq="h"))
    sidste = df["pris"].dropna().index.max()
    cuts = [sidste - pd.Timedelta(days=DAGE_TEST * k) for k in range(FOLDS, 0, -1)]
    print("Data til", sidste, "testperioder fra", [c.strftime("%Y-%m-%d") for c in cuts], f"({time.time() - t0:.0f} s)")
    try:
        ekstra = hent_ekstra_vejr()
        print("Ekstra vejrpunkter hentet:", list(ekstra.columns), f"({time.time() - t0:.0f} s)")
    except BaseException as ex:
        print("Ekstra vejr kunne ikke hentes:", type(ex).__name__, ex)
        ekstra = None

    ud = []

    def rapporter(r):
        ud.append(r)
        print(json.dumps(r, ensure_ascii=False), f"({time.time() - t0:.0f} s)", flush=True)

    # A. nuværende model
    _, X0 = e.lav_features(df)
    y0 = df["pris"].reindex(X0.index).to_numpy()
    res = koer(X0, y0, X0.index, None, False, cuts)
    rapporter(metrik("A nuværende", res, y0, X0.index, np.zeros(len(X0), dtype=int)))

    varianter = {}
    for hd, ek in ((False, False), (True, False), (True, True)):
        if ek and ekstra is None:
            continue
        Xs, p = stakket(df, hd, ekstra if ek else None)
        y = p.reindex(Xs.index).to_numpy()
        jj = Xs["j"].to_numpy()
        tag = " + helligdage" if hd else ""
        tag += " + vejr i nabolandene" if ek else ""
        for navn, resid in (("B niveau", False), ("C niveau, relativt", True)):
            res = koer(Xs, y, Xs.index, "niv168", resid, cuts)
            varianter[navn + tag] = res
            rapporter(metrik(navn + tag, res, y, Xs.index, jj))
    # E. gennemsnit af B og C med alle ekstra features
    nøgler = list(varianter)
    b = [k for k in nøgler if k.startswith("B ")][-1]
    c = [k for k in nøgler if k.startswith("C ")][-1]
    rapporter(metrik("E gennemsnit af (" + b + ") og (" + c + ")", ensemble([varianter[b], varianter[c]]), y, Xs.index, jj))

    print("\n=== Resultat (kr/kWh, lavere er bedre). Kalibreret = bias rettet efter de 30 dage før, som i appen ===")
    print(f"{'Variant':<70}{'MAE':>7}{'kal.':>7}{'bias':>8}{'form':>7}{'niveau':>8}")
    for r in sorted(ud, key=lambda x: x["mae_kal"]):
        print(f"{r['navn']:<70}{r['mae']:>7.3f}{r['mae_kal']:>7.3f}{r['bias_kal']:>+8.3f}{r['form']:>7.3f}{r['niveau']:>8.3f}")
    print("form = fejl i døgnets forløb (hvilke timer er billigst), niveau = fejl i døgnets gennemsnit")
    print("Kalibreret MAE pr. dag efter kendte priser (dag 2 / 3 / 4):")
    for r in ud:
        if "mae_kal_j1" in r:
            print(f"  {r['navn']:<70}{r['mae_kal_j1']:.3f} / {r['mae_kal_j2']:.3f} / {r['mae_kal_j3']:.3f}")
    prob_forecasts()
    print(f"\nTid: {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
