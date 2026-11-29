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


def stakket(df, med_helligdag):
    """Én række pr. (time, j). Prishistorik slutter ved udgangen af dag (mål-dag minus j)."""
    df = df.reindex(pd.date_range(df.index.min(), df.index.max(), freq="h"))
    p = df["pris"]
    base = basis(df)
    lokal = base.index.tz_convert(TZ)
    if med_helligdag:
        base["helligdag"] = helligdag(lokal)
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

    ud = []
    # A. nuværende model: lag fra mindst 96 timer, ét sæt rækker pr. time
    _, X0 = e.lav_features(df)
    y0 = df["pris"].reindex(X0.index).to_numpy()
    tid0 = X0.index
    j0 = np.zeros(len(X0), dtype=int)
    # Ens målestok: nuværende model rammer alle j lige godt, så vi tæller den med for hvert j
    r = evaluer("A nuværende", X0, y0, j0, tid0, None, False, False, cuts)
    for jj in JS:
        r[f"j{jj}"] = r.pop("j0") if jj == JS[0] else r[f"j{JS[0]}"]
    r["gns"] = float(np.mean([r[f"j{jj}"] for jj in JS]))
    ud.append(r)
    print(json.dumps(r), f"({time.time() - t0:.0f} s)", flush=True)

    for med_hd in (False, True):
        Xs, p = stakket(df, med_hd)
        y = p.reindex(Xs.index).to_numpy()
        jj = Xs["j"].to_numpy()
        tid = Xs.index
        sfx = " + helligdage" if med_hd else ""
        for navn, resid, hurtig in ((f"B niveau{sfx}", False, False), (f"C niveau, rest efter niveau{sfx}", True, False),
                                    (f"D som C, afdæmpet model{sfx}", True, True)):
            if med_hd and navn.startswith("B"):
                continue
            r = evaluer(navn, Xs, y, jj, tid, "niv168", resid, hurtig, cuts)
            ud.append(r)
            print(json.dumps(r), f"({time.time() - t0:.0f} s)", flush=True)

    print("\n=== Resultat: fejl (MAE, kr/kWh) i gennemsnit over testperioderne, lavere er bedre ===")
    print(f"{'Variant':<44}{'dag 2':>8}{'dag 3':>8}{'dag 4':>8}{'gns':>8}{'bias':>8}{'uden bias':>11}")
    for r in sorted(ud, key=lambda x: x["gns"]):
        print(f"{r['navn']:<44}{r['j1']:>8.3f}{r['j2']:>8.3f}{r['j3']:>8.3f}{r['gns']:>8.3f}{r['bias']:>+8.3f}{r['mae_uden_bias']:>11.3f}")
    print("Bias pr. testperiode (ældst til nyest):")
    for r in ud:
        print(f"  {r['navn']:<44}{r['bias_pr_periode']}")
    prob_forecasts()
    print(f"\nTid: {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
