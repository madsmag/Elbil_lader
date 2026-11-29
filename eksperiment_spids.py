"""Forsøg: hvorfor rammer prognosen nogle dage for lavt, og kan det forbedres? Køres af GitHub-handlingen.
Sammenligner varianter af model 2 på tre testperioder à 30 dage og lister de dage, hvor prognosen ramte mest ved siden af.

  python eksperiment_spids.py [DK1|DK2]
"""
import sys
import time

import numpy as np
import pandas as pd

import elbil_lader as e

TZ = e.TZ
DAGE = 30
FOLDS = 3


def maal_dag(r):
    """Døgnmål for en koer_backtest2-måling: niveaufejl (døgngennemsnit) og formfejl (døgnets forløb)."""
    p, y, j, tid = r["kal_p"]["median"].to_numpy(), r["yt"], r["j"], r["tid"]
    d = pd.DataFrame({"y": y, "p": p, "j": j, "d": np.asarray(tid.tz_convert(TZ).date)})
    d = d[d.groupby(["j", "d"])["y"].transform("size") >= 23]
    g = d.groupby(["j", "d"])
    niveau = float(np.mean(np.abs(g["p"].mean() - g["y"].mean())))
    form = float(np.mean(np.abs((d["p"] - g["p"].transform("mean")) - (d["y"] - g["y"].transform("mean")))))
    return niveau, form


def main():
    if len(sys.argv) > 1:
        e.OMRAADE = sys.argv[1]
    t0 = time.time()
    print(f"Forsøg for {e.OMRAADE}")
    vejr = e.hent_vejr(True)
    priser = e.hent_priser(True)
    ekstra = e.hent_ekstra_vejr(True)
    df = vejr.join(priser.rename("pris"), how="outer")
    nabo = None
    gas = e.hent_gaspris(True)
    if gas is not None:
        print("Gaspris TTF: ", len(gas), "dage,", gas.index.min().date(), "til", gas.index.max().date(), "| seneste", round(float(gas.iloc[-1]), 1),
              "EUR/MWh | for et år siden", round(float(gas.iloc[-365]), 1) if len(gas) > 365 else None)
        dp = df["pris"].resample("D").mean()
        gd = gas.copy(); gd.index = gd.index - pd.Timedelta(days=1)
        print("Korrelation mellem dagspris og TTF (samme dag):", round(float(pd.concat([dp, gd], axis=1).dropna().corr().iloc[0, 1]), 2))
    sidste = df["pris"].dropna().index.max()
    print("Data til", sidste, f"({time.time() - t0:.0f} s)", "ekstra vejr:", None if ekstra is None else list(ekstra.columns))

    varianter = [("F nu (version 1.7)", True, e.HALVERING_DAGE, False)]
    if gas is not None:
        varianter.append(("I som F + gaspris (TTF)", True, e.HALVERING_DAGE, True))
    resultat = {}
    diag_x = {}
    for navn, udv, halv, nb in varianter:
        rs = []
        for f in range(FOLDS):
            slut = sidste - pd.Timedelta(days=DAGE * f)
            d = df[df.index <= slut + pd.Timedelta(hours=1)].copy()
            d.loc[d.index > slut, "pris"] = np.nan
            d2, Xs = e.lav_features2(d, ekstra, udvidet=udv, gas=gas if nb else None)
            r = e.koer_backtest2(d2, Xs, DAGE, halv, True)
            niv, form = maal_dag(r)
            rs.append({"mae": r["kal"]["mae"], "bias": r["kal"]["bias"], "dk": r["kal"]["daekning"], "over": r["kal"]["over"],
                       "under": r["kal"]["under"], "niv": niv, "form": form, "base": r["mae_base"], "j": r["mae_j"]})
            if f == 0 and navn.startswith("F"):       # seneste periode, til diagnose af de værste dage
                y, jj, tid = d2["pris"].reindex(Xs.index).to_numpy(), Xs["j"].to_numpy(), Xs.index
                cut = d2["pris"].dropna().index.max() - pd.Timedelta(days=DAGE)
                te = ~np.isnan(y) & (tid >= cut) & (jj <= 3)
                diag_x = {"X": Xs[te], "r": r}
            print(f"  {navn} periode {f + 1}/{FOLDS} klar ({time.time() - t0:.0f} s)", flush=True)
        resultat[navn] = rs

    print("\n=== Resultat: kalibreret, gennemsnit over tre perioder à 30 dage (kr/kWh) ===")
    print(f"{'Variant':<40}{'MAE':>7}{'bias':>8}{'dæk.':>7}{'over':>7}{'niveau':>8}{'form':>7}{'dag2':>7}{'dag3':>7}{'dag4':>7}")
    for navn, rs in resultat.items():
        m = lambda k: float(np.mean([x[k] for x in rs]))
        j = {k: float(np.mean([x["j"][k] for x in rs])) for k in rs[0]["j"]}
        print(f"{navn:<40}{m('mae'):>7.3f}{m('bias'):>+8.3f}{m('dk'):>7.0%}{m('over'):>7.0%}{m('niv'):>8.3f}{m('form'):>7.3f}"
              f"{j.get(1, np.nan):>7.3f}{j.get(2, np.nan):>7.3f}{j.get(3, np.nan):>7.3f}")
    print("Perioder (ældst først) MAE:")
    for navn, rs in resultat.items():
        print(f"  {navn:<40}", [round(x["mae"], 3) for x in reversed(rs)])

    # Diagnose: de værste dage i den seneste periode (dag 3 efter kendte priser, j = 2)
    X, r = diag_x["X"], diag_x["r"]
    d = pd.DataFrame({"y": r["yt"], "p": r["kal_p"]["median"].to_numpy(), "j": r["j"]}, index=r["tid"])
    for c in ("vind", "w_hav", "w_de", "s_de", "temp", "sol", "helligdag", "niv168"):
        if c in X:
            d[c] = X[c].to_numpy()
    d = d[d["j"] == 2]
    d["dato"] = np.asarray(d.index.tz_convert(TZ).date)
    d["ugedag"] = d.index.tz_convert(TZ).day_name().str[:3]
    g = d.groupby("dato").agg(y=("y", "mean"), p=("p", "mean"), ymax=("y", "max"), pmax=("p", "max"), ugedag=("ugedag", "first"),
                              vind=("vind", "mean"), w_hav=("w_hav", "mean"), w_de=("w_de", "mean"), s_de=("s_de", "mean"),
                              temp=("temp", "mean"), sol=("sol", "mean"), hd=("helligdag", "max"), niv=("niv168", "mean"))
    g["fejl"] = g["p"] - g["y"]
    print("\n=== De 12 dage, hvor prognosen lå mest for lavt (dag 3 efter kendte priser, seneste 30 dage) ===")
    print(g.sort_values("fejl").head(12).round(2).to_string())
    print("\nDe 6 dage, hvor prognosen lå mest for højt:")
    print(g.sort_values("fejl").tail(6).round(2).to_string())
    print("\nSamlet: gennemsnitlig fejl", round(float(g["fejl"].mean()), 3), "| dage for lavt med mere end 0,5 kr:", int((g["fejl"] < -0.5).sum()), "af", len(g))
    cor = g[["fejl", "vind", "w_hav", "w_de", "s_de", "temp", "sol", "niv"]].corr()["fejl"].round(2)
    print("Sammenhæng mellem døgnfejl og vejr/niveau (korrelation):", cor.drop("fejl").to_dict())
    print(f"\nTid: {time.time() - t0:.0f} s")


if __name__ == "__main__":
    main()
