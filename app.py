import difflib
import json
import os
import re
import time
import unicodedata
import urllib.request
import numpy as np
import pandas as pd
import streamlit as st
from math import exp, factorial

# ---------- RÉGLAGES ----------
SAISONS = ["2223", "2324", "2425", "2526", "2627"]
CHAMPIONNATS = {
    "Ligue 1 (France)": "F1",
    "Premier League (Angleterre)": "E0",
    "La Liga (Espagne)": "SP1",
    "Serie A (Italie)": "I1",
    "Bundesliga (Allemagne)": "D1",
}
NOM_LDC = "Ligue des champions (UEFA)"
NOM_CAN = "CAN (Coupe d'Afrique des nations)"
COMPETITIONS = list(CHAMPIONNATS.keys()) + [NOM_LDC, NOM_CAN]

DEMI_VIE = 500        # championnats
LISSAGE = 3
LDC_DEMI_VIE = 365    # Ligue des champions
LDC_LISSAGE = 6
CAN_DEMI_VIE = 730    # CAN
CAN_LISSAGE = 4
PART_COTES = 0.75     # part des cotes dans le mélange (si les cotes sont saisies)

SAISONS_LDC = ["2020-21", "2021-22", "2022-23", "2023-24", "2024-25", "2025-26", "2026-27"]
URL_LDC = "https://raw.githubusercontent.com/openfootball/europe-champions-league/master/{}/cl.txt"
URL_INTER = "https://raw.githubusercontent.com/martj42/international_results/master/results.csv"

MOIS = {"Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
        "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12}
RE_DATE = re.compile(r"^\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+([A-Z][a-z]{2})\s+(\d{1,2})(?:\s+(\d{4}))?\s*$")
RE_MATCH = re.compile(r"^\s*(?:\d{1,2}:\d{2}\s+)?(.+?\([A-Z]{3}\))\s+v\s+(.+?\([A-Z]{3}\))\s+(\d+-\d+.*)$")
RE_SCORE = re.compile(r"(\d+)-(\d+)")


# ---------- 1. DONNÉES ----------
@st.cache_data(ttl=3600)
def charger_ligue_base(code):
    morceaux = []
    for s in SAISONS:
        url = f"https://www.football-data.co.uk/mmz4281/{s}/{code}.csv"
        try:
            df = pd.read_csv(url, encoding="latin-1")
            df = df[["Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG"]].dropna()
            df["Saison"] = s
            morceaux.append(df)
        except Exception:
            pass
    if not morceaux:
        return None
    df = pd.concat(morceaux, ignore_index=True)
    df["Date"] = pd.to_datetime(df["Date"], dayfirst=True, format="mixed", errors="coerce")
    df["neutral"] = False
    return df.dropna(subset=["Date"]).sort_values("Date").reset_index(drop=True)


def score_90(s):
    """Score après 90 minutes (on ignore prolongations et tirs au but)."""
    m_par = re.search(r"\(([^)]*)\)", s)
    if ("a.e.t." in s or "pen." in s) and m_par:
        m = RE_SCORE.match(m_par.group(1).strip())
        if m:
            return int(m.group(1)), int(m.group(2))
    m = RE_SCORE.match(s)
    return int(m.group(1)), int(m.group(2))


def lire_fichier_ldc(texte, saison):
    """Transforme le texte d'une saison de LDC en liste de matchs."""
    an_debut = int(saison[:4])
    date = None
    neutre = False
    matchs = []
    for l in texte.splitlines():
        sl = l.strip()
        if not sl or sl[0] in "#=":
            continue
        if not sl[0].isalnum():  # ligne d'étape (League, Playoffs, Finals...)
            neutre = sl.endswith(", Final")
            continue
        md = RE_DATE.match(l)
        if md:
            mois = MOIS[md.group(1)]
            if md.group(3):
                an = int(md.group(3))
            else:
                an = an_debut if mois >= 7 else an_debut + 1
            date = pd.Timestamp(year=an, month=mois, day=int(md.group(2)))
            continue
        mm = RE_MATCH.match(l)
        if mm and date is not None:
            g1, g2 = score_90(mm.group(3))
            matchs.append({"Saison": saison, "Date": date,
                           "HomeTeam": mm.group(1), "AwayTeam": mm.group(2),
                           "FTHG": g1, "FTAG": g2, "neutral": neutre})
    return matchs


@st.cache_data(ttl=3600)
def charger_ldc():
    lignes = []
    for s in SAISONS_LDC:
        for essai in range(2):
            try:
                texte = urllib.request.urlopen(URL_LDC.format(s), timeout=30).read().decode("utf-8", errors="replace")
                lignes += lire_fichier_ldc(texte, s)
                break
            except Exception:
                time.sleep(1)
    if not lignes:
        return None
    return pd.DataFrame(lignes).sort_values("Date").reset_index(drop=True)


# Résultats corrigés à la main quand une source est en retard ou se trompe
# (date, équipe 1, équipe 2, buts équipe 1, buts équipe 2)
CORRECTIONS = [
    # Finale CAN 2025 : score joué 1-0 pour le Sénégal, rétabli par le TAS le 24/11/2026
    ("2026-01-18", "Senegal", "Morocco", 1, 0),
]


def appliquer_corrections(df):
    for date, a, b, ga, gb in CORRECTIONS:
        d = pd.Timestamp(date)
        m1 = (df["Date"] == d) & (df["HomeTeam"] == a) & (df["AwayTeam"] == b)
        m2 = (df["Date"] == d) & (df["HomeTeam"] == b) & (df["AwayTeam"] == a)
        df.loc[m1, "FTHG"] = ga
        df.loc[m1, "FTAG"] = gb
        df.loc[m2, "FTHG"] = gb
        df.loc[m2, "FTAG"] = ga
    return df


@st.cache_data(ttl=3600)
def charger_can():
    try:
        r = pd.read_csv(URL_INTER)
    except Exception:
        return None
    r["Date"] = pd.to_datetime(r["date"], errors="coerce")
    r = r.dropna(subset=["Date", "home_score", "away_score"])
    r = r[r["Date"] >= pd.Timestamp("2016-01-01")].copy()
    r = r.rename(columns={"home_team": "HomeTeam", "away_team": "AwayTeam",
                          "home_score": "FTHG", "away_score": "FTAG"})
    r["neutral"] = r["neutral"].astype(str).str.upper().eq("TRUE")
    cols = ["Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "neutral", "tournament"]
    r = r[cols].sort_values("Date").reset_index(drop=True)
    return appliquer_corrections(r)


# ---------- 2. MODÈLES ----------
@st.cache_data(ttl=3600)
def ajuster_ligue(hist, date_ref, demi_vie, K, n_iter=30):
    equipes = sorted(set(hist["HomeTeam"]) | set(hist["AwayTeam"]))
    idx = {t: i for i, t in enumerate(equipes)}
    n = len(equipes)
    h = hist["HomeTeam"].map(idx).values.astype(int)
    a = hist["AwayTeam"].map(idx).values.astype(int)
    gh = hist["FTHG"].values.astype(float)
    ga = hist["FTAG"].values.astype(float)
    jours = (date_ref - hist["Date"]).dt.days.values.astype(float)
    w = 0.5 ** (jours / demi_vie)

    att = np.ones(n)
    dfn = np.ones(n)
    mu = (w * ga).sum() / w.sum()
    H = (w * gh).sum() / (w * ga).sum()

    for _ in range(n_iter):
        num = np.bincount(h, w * gh, n) + np.bincount(a, w * ga, n)
        den = np.bincount(h, w * mu * H * dfn[a], n) + np.bincount(a, w * mu * dfn[h], n)
        att = (num + K) / (den + K)
        num = np.bincount(h, w * ga, n) + np.bincount(a, w * gh, n)
        den = np.bincount(h, w * mu * att[a], n) + np.bincount(a, w * mu * H * att[h], n)
        dfn = (num + K) / (den + K)
        m = dfn.mean()
        dfn = dfn / m
        att = att * m
        H = (w * gh).sum() / (w * mu * att[h] * dfn[a]).sum()
        mu = (w * ga).sum() / (w * att[a] * dfn[h]).sum()

    return idx, att, dfn, mu, H


@st.cache_data(ttl=3600)
def ajuster_neutre(hist, date_ref, demi_vie, K, n_iter=25):
    """Même idée, avec gestion du terrain neutre (LDC et CAN)."""
    equipes = sorted(set(hist["HomeTeam"]) | set(hist["AwayTeam"]))
    idx = {t: i for i, t in enumerate(equipes)}
    n = len(equipes)
    h = hist["HomeTeam"].map(idx).values.astype(int)
    a = hist["AwayTeam"].map(idx).values.astype(int)
    gh = hist["FTHG"].values.astype(float)
    ga = hist["FTAG"].values.astype(float)
    nn = (~hist["neutral"].values.astype(bool)).astype(float)  # 1 si pas terrain neutre
    jours = (date_ref - hist["Date"]).dt.days.values.astype(float)
    w = 0.5 ** (jours / demi_vie)

    att = np.ones(n)
    dfn = np.ones(n)
    mu = (w * (gh + ga)).sum() / (2 * w.sum())
    H = 1.2

    for _ in range(n_iter):
        Hf = 1 + nn * (H - 1)
        num = np.bincount(h, w * gh, n) + np.bincount(a, w * ga, n)
        den = np.bincount(h, w * mu * Hf * dfn[a], n) + np.bincount(a, w * mu * dfn[h], n)
        att = (num + K) / (den + K)
        num = np.bincount(h, w * ga, n) + np.bincount(a, w * gh, n)
        den = np.bincount(h, w * mu * att[a], n) + np.bincount(a, w * mu * Hf * att[h], n)
        dfn = (num + K) / (den + K)
        m = dfn.mean()
        dfn = dfn / m
        att = att * m
        base_h = (w * mu * att[h] * dfn[a] * nn).sum()
        if base_h > 0:
            H = (w * gh * nn).sum() / base_h
        Hf = 1 + nn * (H - 1)
        mu = (w * (gh + ga)).sum() / (w * (Hf * att[h] * dfn[a] + att[a] * dfn[h])).sum()

    return idx, att, dfn, mu, H


def poisson(k, lam):
    return exp(-lam) * lam**k / factorial(k)


def buts_attendus(modele, dom, ext, neutre):
    idx, att, dfn, mu, H = modele
    ad = att[idx[dom]] if dom in idx else 1.0
    dd = dfn[idx[dom]] if dom in idx else 1.0
    ae = att[idx[ext]] if ext in idx else 1.0
    de = dfn[idx[ext]] if ext in idx else 1.0
    Hf = 1.0 if neutre else H
    return mu * Hf * ad * de, mu * ae * dd


def repartition(buts_dom, buts_ext):
    v = n = d = 0.0
    meilleur_score, meilleure_proba = (0, 0), 0.0
    for i in range(10):
        for j in range(10):
            p = poisson(i, buts_dom) * poisson(j, buts_ext)
            if i > j:
                v += p
            elif i == j:
                n += p
            else:
                d += p
            if p > meilleure_proba:
                meilleur_score, meilleure_proba = (i, j), p
    total = v + n + d
    return v / total, n / total, d / total, meilleur_score


def niveau(p):
    if p >= 0.75:
        return "🟢 Très probable"
    if p >= 0.60:
        return "🟡 Probable"
    if p >= 0.45:
        return "🟠 Incertain"
    return "🔴 Peu probable"


# ---------- 3. CONTEXTE (affiché, pas dans les probabilités) ----------
def matchs_equipe(df, eq):
    return df[(df["HomeTeam"] == eq) | (df["AwayTeam"] == eq)]


def lire_match(r, eq):
    est_dom = r.HomeTeam == eq
    gf = int(r.FTHG if est_dom else r.FTAG)
    ga = int(r.FTAG if est_dom else r.FTHG)
    res = "V" if gf > ga else ("N" if gf == ga else "D")
    return gf, ga, res


def forme(df, eq, n=5):
    m = matchs_equipe(df, eq).tail(n)
    lettres, pts, gf, ga = [], 0, 0, 0
    for r in m.itertuples():
        f, c, res = lire_match(r, eq)
        lettres.append(res)
        pts += 3 if res == "V" else (1 if res == "N" else 0)
        gf += f
        ga += c
    return " ".join(lettres), pts, gf, ga, len(m)


def stats_lieu(df_s, eq, domicile):
    m = df_s[df_s["HomeTeam"] == eq] if domicile else df_s[df_s["AwayTeam"] == eq]
    if len(m) == 0:
        return None
    pts, gf, ga = 0, 0, 0
    for r in m.itertuples():
        f, c, res = lire_match(r, eq)
        pts += 3 if res == "V" else (1 if res == "N" else 0)
        gf += f
        ga += c
    return len(m), pts, gf, ga


def repos(df, eq, date_ref):
    m = matchs_equipe(df, eq)
    if len(m) == 0:
        return None
    return (date_ref - m["Date"].max()).days


def h2h(df, a, b, n=5):
    m = df[((df["HomeTeam"] == a) & (df["AwayTeam"] == b)) |
           ((df["HomeTeam"] == b) & (df["AwayTeam"] == a))].tail(n)
    va = vb = nul = 0
    lignes = []
    for r in m.itertuples():
        fa, fb, res = lire_match(r, a)
        if res == "V":
            va += 1
        elif res == "D":
            vb += 1
        else:
            nul += 1
        lignes.append(f"{r.Date:%d/%m/%Y} : {r.HomeTeam} {int(r.FTHG)}-{int(r.FTAG)} {r.AwayTeam}")
    return va, nul, vb, lignes


def classement(df_s):
    t = {}
    for r in df_s.itertuples():
        for eq, f, c in ((r.HomeTeam, r.FTHG, r.FTAG), (r.AwayTeam, r.FTAG, r.FTHG)):
            s = t.setdefault(eq, {"J": 0, "Pts": 0, "BP": 0, "BC": 0})
            s["J"] += 1
            s["BP"] += int(f)
            s["BC"] += int(c)
            s["Pts"] += 3 if f > c else (1 if f == c else 0)
    tab = pd.DataFrame(t).T
    tab["Diff"] = tab["BP"] - tab["BC"]
    tab = tab.sort_values(["Pts", "Diff", "BP"], ascending=False)
    tab.insert(0, "Rang", range(1, len(tab) + 1))
    return tab


@st.cache_data(ttl=1800)
def charger_fixtures():
    """Matchs à venir publiés par football-data.co.uk (quelques jours seulement)."""
    try:
        f = pd.read_csv("https://www.football-data.co.uk/fixtures.csv", encoding="utf-8-sig")
    except Exception:
        return None
    f.columns = [c.strip().replace("ï»¿", "").replace("\ufeff", "") for c in f.columns]
    f["Date"] = pd.to_datetime(f["Date"], dayfirst=True, format="mixed", errors="coerce")
    f = f.dropna(subset=["Date", "HomeTeam", "AwayTeam"])
    return f[["Div", "Date", "Time", "HomeTeam", "AwayTeam"]].reset_index(drop=True)


def tableau_du_jour():
    """Pronostics des matchs du jour pour nos championnats (None si la source est indisponible)."""
    fx = fixtures_du_jour()
    if fx is None:
        return None
    aujourdhui = pd.Timestamp.today().normalize()
    resultats = []
    for nom, code in CHAMPIONNATS.items():
        m = fx[fx["Div"] == code].sort_values("Time")
        if len(m) == 0:
            continue
        df_l = charger_ligue(code)
        if df_l is None or len(df_l) < 100:
            continue
        modele = ajuster_ligue(df_l, aujourdhui, DEMI_VIE, LISSAGE)
        lignes = []
        for r in m.itertuples():
            bd, be = buts_attendus(modele, r.HomeTeam, r.AwayTeam, False)
            pv, pn, pd_, _ = repartition(bd, be)
            lam = bd + be
            p_moins = exp(-lam) * (1 + lam)
            marches = [
                (f"Victoire {r.HomeTeam} (1)", pv),
                ("Nul (X)", pn),
                (f"Victoire {r.AwayTeam} (2)", pd_),
                (f"{r.HomeTeam} ou nul (1X)", pv + pn),
                (f"Nul ou {r.AwayTeam} (X2)", pn + pd_),
                ("Pas de nul (12)", pv + pd_),
                ("Plus de 1,5 buts", 1 - p_moins),
                ("Moins de 1,5 but", p_moins),
            ]
            meilleur = max(marches, key=lambda x: x[1])
            if "·" not in str(r.Time):
                CANDIDATS_JOUR.append({"comp": nom, "heure": r.Time if pd.notna(r.Time) else "",
                                       "match": f"{r.HomeTeam} - {r.AwayTeam}", "marche": meilleur[0], "p": meilleur[1]})
            lignes.append({
                "Heure": r.Time if pd.notna(r.Time) else "",
                "Match": f"{r.HomeTeam} - {r.AwayTeam}",
                "1": f"{pv:.0%}",
                "X": f"{pn:.0%}",
                "2": f"{pd_:.0%}",
                "Choix le plus sûr": f"{meilleur[0]} ({meilleur[1]:.0%})",
                "Niveau": niveau(meilleur[1]),
            })
        resultats.append((nom, pd.DataFrame(lignes)))
    return resultats


@st.cache_data(ttl=3600)
def historique(df, nb=40):
    """Rejoue PredictAi sur les nb derniers matchs, avec les seules données connues avant chaque match."""
    lignes = []
    bilan = {"nb_matchs": 0, "tres": 0, "tres_ok": 0, "choix": 0, "choix_ok": 0}
    for i in range(len(df) - nb, len(df)):
        ligne = df.iloc[i]
        hist = df.iloc[:i]
        dom, ext = ligne["HomeTeam"], ligne["AwayTeam"]
        connus = set(hist["HomeTeam"]) | set(hist["AwayTeam"])
        if dom not in connus or ext not in connus:
            continue
        modele = ajuster_ligue(hist, ligne["Date"], DEMI_VIE, LISSAGE)
        bd, be = buts_attendus(modele, dom, ext, False)
        pv, pn, pd_, _ = repartition(bd, be)
        lam = bd + be
        p_moins = exp(-lam) * (1 + lam)
        gh, ga = int(ligne["FTHG"]), int(ligne["FTAG"])
        total = gh + ga
        marches = [
            ("1", pv, gh > ga),
            ("X", pn, gh == ga),
            ("2", pd_, gh < ga),
            ("1X", pv + pn, gh >= ga),
            ("X2", pn + pd_, gh <= ga),
            ("12", pv + pd_, gh != ga),
            ("Plus de 1,5 buts", 1 - p_moins, total >= 2),
            ("Moins de 1,5 but", p_moins, total <= 1),
        ]
        meilleur = max(marches, key=lambda m: m[1])
        bilan["nb_matchs"] += 1
        bilan["choix"] += 1
        bilan["choix_ok"] += int(meilleur[2])
        tres = [m for m in marches if m[1] >= 0.75]
        for m in tres:
            bilan["tres"] += 1
            bilan["tres_ok"] += int(m[2])
        if tres:
            texte = " · ".join(f"{m[0]} ({m[1]:.0%}) {'✅' if m[2] else '❌'}" for m in tres)
        else:
            texte = "aucun marché très probable"
        lignes.append({
            "Date": f"{ligne['Date']:%d/%m/%Y}",
            "Match": f"{dom} - {ext}",
            "Score": f"{gh}-{ga}",
            "Marchés très probables (✅ réussi, ❌ raté)": texte,
        })
    return lignes[::-1], bilan


# ---------- SOURCE API-FOOTBALL (matchs du jour et résultats de la veille) ----------
IDS_LIGUES = {61: "F1", 39: "E0", 140: "SP1", 135: "I1", 78: "D1"}
NON_RECONNUES = []
MOTS_VIDES = {"fc", "afc", "sc", "cf", "ac", "as", "sk", "fk", "cd", "ud", "rcd", "sv", "vfl", "vfb",
              "tsg", "fsv", "ssc", "ogc", "rc", "us", "club", "de"}
ALIAS = {
    "paris saint germain": "Paris SG", "bayern munchen": "Bayern Munich", "bayern munich": "Bayern Munich",
    "manchester city": "Man City", "manchester united": "Man United", "nottingham forest": "Nott'm Forest",
    "newcastle united": "Newcastle", "hull city": "Hull", "ipswich town": "Ipswich",
    "coventry city": "Coventry", "leeds united": "Leeds", "tottenham hotspur": "Tottenham",
    "brighton hove albion": "Brighton", "west ham united": "West Ham", "wolverhampton wanderers": "Wolves",
    "atletico madrid": "Ath Madrid", "athletic": "Ath Bilbao", "athletic bilbao": "Ath Bilbao",
    "real sociedad": "Sociedad", "espanyol": "Espanol", "rayo vallecano": "Vallecano",
    "real betis": "Betis", "celta vigo": "Celta", "deportivo alaves": "Alaves",
    "deportivo la coruna": "La Coruna", "real oviedo": "Oviedo", "racing santander": "Santander",
    "real valladolid": "Valladolid", "internazionale": "Inter", "hellas verona": "Verona",
    "borussia dortmund": "Dortmund", "bayer leverkusen": "Leverkusen",
    "borussia monchengladbach": "M'gladbach", "eintracht frankfurt": "Ein Frankfurt",
    "hamburger": "Hamburg", "olympique marseille": "Marseille", "olympique lyonnais": "Lyon",
    "stade rennais": "Rennes", "stade brestois": "Brest",
}


def normaliser(nom):
    s = unicodedata.normalize("NFKD", str(nom)).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(m for m in s.split() if m not in MOTS_VIDES and not m.isdigit())


def rapprocher(nom_api, noms_connus):
    """Retrouve le nom utilisé dans nos données pour une équipe de l'API (None si introuvable)."""
    n = normaliser(nom_api)
    cible = ALIAS.get(n)
    if cible and cible in noms_connus:
        return cible
    index = {normaliser(x): x for x in noms_connus}
    if n in index:
        return index[n]
    mots = set(n.split())
    candidats = [x for k, x in index.items() if mots and (set(k.split()) <= mots or mots <= set(k.split()))]
    if len(candidats) == 1:
        return candidats[0]
    proches = difflib.get_close_matches(n, list(index), n=1, cutoff=0.8)
    return index[proches[0]] if proches else None


def cle_api():
    try:
        cle = st.secrets["APIFOOTBALL_KEY"]
    except Exception:
        cle = os.environ.get("APIFOOTBALL_KEY", "")
    return str(cle).strip()


class ErreurApi(Exception):
    pass


ERREURS_API = []
SOURCE_JOUR = ["inconnue"]


def lire_api(fonction, jour_iso):
    """Appelle l'API sans jamais faire planter l'appli ; mémorise la raison d'un échec."""
    try:
        return fonction(jour_iso)
    except Exception as e:
        ERREURS_API.append(f"{jour_iso} : {e}")
        return None


def _appel_matchs(jour_iso):
    """Tous les matchs de nos 5 championnats pour une date (1 requête). None si indisponible."""
    cle = cle_api()
    if not cle:
        raise ErreurApi("clé API absente (secret APIFOOTBALL_KEY introuvable)")
    try:
        req = urllib.request.Request("https://v3.football.api-sports.io/fixtures?date=" + jour_iso,
                                     headers={"x-apisports-key": cle, "User-Agent": "Mozilla/5.0 (PredictAi)"})
        with urllib.request.urlopen(req, timeout=30) as r:
            corps = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        raise ErreurApi(f"appel impossible ({e})")
    if corps.get("errors"):
        raise ErreurApi(f"réponse de l'API : {corps.get('errors')}")
    lignes = []
    for l in corps.get("response", []):
        lid = l["league"]["id"]
        if lid not in IDS_LIGUES:
            continue
        g = l.get("goals") or {}
        lignes.append({"Div": IDS_LIGUES[lid], "DateHeure": l["fixture"]["date"],
                       "Statut": l["fixture"]["status"]["short"],
                       "Dom": l["teams"]["home"]["name"], "Ext": l["teams"]["away"]["name"],
                       "BD": g.get("home"), "BE": g.get("away")})
    return lignes


@st.cache_data(ttl=1800)
def matchs_api_aujourdhui(jour_iso):
    return _appel_matchs(jour_iso)


@st.cache_data(ttl=21600)
def matchs_api_hier(jour_iso):
    return _appel_matchs(jour_iso)


def resultats_recents(code, df_base):
    """Matchs terminés hier et aujourd'hui (API), absents des fichiers de football-data.co.uk."""
    noms = set(df_base["HomeTeam"]) | set(df_base["AwayTeam"])
    saison = df_base["Saison"].max()
    deja = set(zip(df_base.loc[df_base["Saison"] == saison, "HomeTeam"],
                   df_base.loc[df_base["Saison"] == saison, "AwayTeam"]))
    lignes = []
    for decalage, fonction in ((1, matchs_api_hier), (0, matchs_api_aujourdhui)):
        jour = pd.Timestamp.today().normalize() - pd.Timedelta(days=decalage)
        api = lire_api(fonction, jour.strftime("%Y-%m-%d"))
        for m in api or []:
            if m["Div"] != code or m["Statut"] not in ("FT", "AET", "PEN") or m["BD"] is None or m["BE"] is None:
                continue
            h, a = rapprocher(m["Dom"], noms), rapprocher(m["Ext"], noms)
            if h is None or a is None or (h, a) in deja:
                continue
            deja.add((h, a))
            lignes.append({"Date": pd.Timestamp(m["DateHeure"][:10]), "HomeTeam": h, "AwayTeam": a,
                           "FTHG": m["BD"], "FTAG": m["BE"], "Saison": saison, "neutral": False})
    return pd.DataFrame(lignes) if lignes else None


def charger_ligue(code):
    """Fichiers de football-data.co.uk, complétés par les résultats récents d'API-Football."""
    df = charger_ligue_base(code)
    if df is None:
        return None
    sup = resultats_recents(code, df)
    if sup is not None:
        df = pd.concat([df, sup], ignore_index=True).sort_values("Date").reset_index(drop=True)
    return df


def fixtures_du_jour():
    """Matchs du jour : API-Football si disponible, sinon le fichier de football-data.co.uk."""
    aujourdhui = pd.Timestamp.today().normalize()
    api = lire_api(matchs_api_aujourdhui, aujourdhui.strftime("%Y-%m-%d"))
    SOURCE_JOUR[0] = "football-data.co.uk (repli)" if api is None else "API-Football"
    if api is None:
        fx = charger_fixtures()
        if fx is None:
            return None
        return fx[fx["Date"] == aujourdhui]
    NON_RECONNUES.clear()
    noms = {}
    lignes = []
    for m in api:
        if m["Statut"] in ("PST", "CANC", "ABD", "AWD", "WO"):
            continue
        code = m["Div"]
        if code not in noms:
            d = charger_ligue_base(code)
            noms[code] = set() if d is None else set(d["HomeTeam"]) | set(d["AwayTeam"])
        h, a = rapprocher(m["Dom"], noms[code]), rapprocher(m["Ext"], noms[code])
        if h is None or a is None:
            NON_RECONNUES.extend(n for n, r in ((m["Dom"], h), (m["Ext"], a)) if r is None)
            continue
        hh = m["DateHeure"][11:16]
        if m["Statut"] in ("FT", "AET", "PEN"):
            heure = f"{hh} · terminé {m['BD']}-{m['BE']}"
        elif m["Statut"] in ("NS", "TBD"):
            heure = hh
        else:
            heure = f"{hh} · en cours"
        lignes.append({"Div": code, "Date": aujourdhui, "Time": heure, "HomeTeam": h, "AwayTeam": a})
    return pd.DataFrame(lignes, columns=["Div", "Date", "Time", "HomeTeam", "AwayTeam"])


CANDIDATS_JOUR = []
SEUIL_JAMBE = 0.75    # un événement n'entre dans un combiné que s'il est « très probable »
PLAFOND_COTE = 2.0    # cote équivalente cumulée maximale


def construire_combines(candidats, plafond=PLAFOND_COTE, seuil=SEUIL_JAMBE, nb=3):
    """Combine les événements les plus sûrs de matchs différents, tant que la cote cumulée reste <= plafond."""
    cands = sorted((c for c in candidats if c["p"] >= seuil), key=lambda c: -c["p"])
    combines = []
    for debut in range(len(cands)):
        if len(combines) >= nb:
            break
        combo, cote = [], 1.0
        for c in cands[debut:]:
            nouvelle = cote / c["p"]
            if nouvelle <= plafond + 1e-9:
                combo.append(c)
                cote = nouvelle
        if len(combo) >= 2:
            proba = 1.0
            for c in combo:
                proba *= c["p"]
            combines.append({"legs": combo, "cote": cote, "p": proba})
    return combines


MAX_RISQUE = 8   # au-delà, le coupon risqué est signalé comme très long


def construire_coupons_fenetre(candidats, bas=2.0, haut=2.5, seuil=0.75, nb=3, max_jambes=6):
    """Coupons dont la cote équivalente cumulée est comprise entre `bas` et `haut` (les plus probables d'abord)."""
    from itertools import combinations
    cands = sorted((c for c in candidats if c["p"] >= seuil), key=lambda c: -c["p"])[:14]
    trouves = []
    for taille in range(2, min(max_jambes, len(cands)) + 1):
        for sous in combinations(range(len(cands)), taille):
            cote = 1.0
            for i in sous:
                cote /= cands[i]["p"]
            if bas - 1e-9 <= cote <= haut + 1e-9:
                trouves.append((round(cote, 2), taille, -min(cands[i]["p"] for i in sous), sous, cote))
    trouves.sort()  # cote la plus basse de la fenêtre (donc la plus probable), puis moins d'événements
    coupons, choisis = [], []
    for _, _, _, sous, cote in trouves:
        s = set(sous)
        if any(len(s & d) > len(s) // 2 for d in choisis):
            continue  # trop proche d'un coupon déjà retenu
        choisis.append(s)
        coupons.append({"legs": [cands[i] for i in sous], "cote": cote, "p": 1.0 / cote})
        if len(coupons) >= nb:
            break
    return coupons


def tableau_coupon(legs):
    return pd.DataFrame([
        {"Heure": c["heure"], "Compétition": c["comp"], "Match": c["match"], "Événement": c["marche"],
         "Probabilité": f"{c['p']:.0%}", "Cote équivalente": f"{1 / c['p']:.2f}"}
        for c in legs
    ])


# ---------- 4. INTERFACE ----------
st.set_page_config(page_title="PredictAi", page_icon="⚽")
st.title("⚽ PredictAi")
st.caption("Pronostics football par statistiques")
st.info(
    "PredictAi est un outil d'information statistique : il ne prend aucun pari. "
    "Les probabilités sont des estimations, aucun résultat n'est garanti, et ce n'est pas un conseil de pari. "
    "Réservé aux personnes majeures. Les jeux d'argent comportent des risques (perte d'argent, dépendance) : "
    "ne misez jamais plus que ce que vous pouvez perdre."
)

st.subheader("📅 Matchs du jour")
with st.spinner("Calcul des matchs du jour..."):
    try:
        du_jour = tableau_du_jour()
    except Exception:
        du_jour = None
if du_jour is None:
    st.caption("Liste des matchs du jour indisponible pour le moment.")
elif len(du_jour) == 0:
    st.caption("Aucun match du jour dans la source pour nos championnats.")
else:
    for nom_j, tab_j in du_jour:
        st.markdown(f"**{nom_j}**")
        st.dataframe(tab_j, hide_index=True, width="stretch")
st.caption(
    "Matchs fournis par API-Football (à défaut, par football-data.co.uk). Heures GMT. "
    "Ligue des champions et CAN : pas de calendrier pour l'instant."
)
st.subheader("🎯 Coupons du jour (cote équivalente de 2,00 à 2,50)")
coupons_cote2 = construire_coupons_fenetre(CANDIDATS_JOUR)
if not coupons_cote2:
    st.caption(
        "Pas assez d'événements « très probables » (75 % et plus) dans des matchs à venir aujourd'hui "
        "pour former un coupon de cote équivalente 2,00 à 2,50."
    )
for k_c, comb in enumerate(coupons_cote2, 1):
    st.markdown(
        f"**Coupon {k_c}** : cote équivalente **{comb['cote']:.2f}** | "
        f"probabilité estimée que tout se réalise : **{comb['p']:.0%}**"
    )
    st.dataframe(tableau_coupon(comb["legs"]), hide_index=True, width="stretch")
st.caption(
    "Un événement par match, choisi parmi les plus probables. La cote équivalente est calculée par le modèle "
    "(1 divisé par la probabilité, sans marge) : ce n'est pas une cote de bookmaker, qui serait plus basse. "
    "Une cote de 2,00 à 2,50 correspond à 40 à 50 % de chances que tout se réalise. "
    "Un coupon est raté dès qu'un seul événement échoue. Estimations statistiques, ni conseil de pari ni garantie."
)

st.subheader("⚠️ Coupons risqués")
st.warning(
    "Ces deux coupons sont **risqués** : ils réunissent tous les événements retenus, donc la probabilité que "
    "tout se réalise peut être faible (elle est affichée pour chacun). Un seul événement raté fait perdre tout le coupon. "
    "**Jouez de manière responsable** : ne misez jamais plus que ce que vous pouvez vous permettre de perdre, "
    "ne cherchez pas à vous refaire après une perte, et faites une pause si le jeu cesse d'être un plaisir. "
    "Réservé aux personnes majeures. PredictAi ne prend aucun pari et ne garantit aucun résultat."
)
tries = sorted((c for c in CANDIDATS_JOUR if c["p"] >= 0.75), key=lambda c: -c["p"])
probables = sorted((c for c in CANDIDATS_JOUR if c["p"] >= 0.60), key=lambda c: -c["p"])
risques = []
if len(tries) >= 2:
    risques.append(("Tous les événements très probables (75 % et plus)", tries))
if len(probables) >= 2 and {c["match"] for c in probables} != {c["match"] for c in tries}:
    risques.append(("Événements très probables et probables (60 % et plus)", probables))
if not risques:
    st.caption("Pas assez d'événements probables dans des matchs à venir aujourd'hui pour former ces coupons.")
for titre_r, legs_r in risques:
    cote_r, proba_r = 1.0, 1.0
    for c in legs_r:
        cote_r /= c["p"]
        proba_r *= c["p"]
    un_sur = 1 / proba_r
    un_sur_txt = f"{un_sur:.1f}".replace(".", ",") if un_sur < 10 else f"{un_sur:.0f}"
    proba_txt = "moins de 0,1 %" if proba_r < 0.001 else f"{proba_r:.1%}".replace(".", ",").replace("%", " %")
    st.markdown(
        f"**{titre_r}** : {len(legs_r)} événements | cote équivalente **{cote_r:.2f}** | "
        f"probabilité estimée que tout se réalise : **{proba_txt}** (environ 1 chance sur {un_sur_txt})"
    )
    if len(legs_r) > MAX_RISQUE:
        st.caption(
            f"Ce coupon réunit {len(legs_r)} événements : il est très long, et la probabilité "
            "que tous se réalisent est très faible."
        )
    st.dataframe(tableau_coupon(legs_r), hide_index=True, width="stretch")
if NON_RECONNUES:
    st.caption("Équipes non reconnues (matchs ignorés) : " + ", ".join(sorted(set(NON_RECONNUES))))
with st.expander("🔧 Diagnostic des données"):
    st.write(f"Source des matchs du jour : **{SOURCE_JOUR[0]}**")
    st.write(f"Clé API-Football détectée : **{'oui' if cle_api() else 'non'}** (longueur : {len(cle_api())})")
    if ERREURS_API:
        for e_api in sorted(set(ERREURS_API)):
            st.write("• " + e_api)
    else:
        st.write("Aucune erreur d'API sur ce chargement.")

st.subheader("📜 Historique de PredictAi")
nom_h = st.selectbox("Historique : choisir un championnat", list(CHAMPIONNATS.keys()), key="hist_champ")
if st.checkbox("Afficher l'historique des 40 derniers matchs", key="hist_voir"):
    df_h = charger_ligue(CHAMPIONNATS[nom_h])
    if df_h is None or len(df_h) < 300:
        st.caption("Données indisponibles pour le moment.")
    else:
        with st.spinner("Calcul de l'historique..."):
            lignes_h, bilan = historique(df_h)
        if bilan["nb_matchs"] == 0:
            st.caption("Pas assez de matchs pour afficher l'historique.")
        else:
            h1, h2 = st.columns(2)
            h1.metric(
                "Marchés « très probables » réussis",
                f"{bilan['tres_ok']} / {bilan['tres']} ({bilan['tres_ok'] / max(bilan['tres'], 1):.0%})",
            )
            h2.metric(
                "« Choix le plus sûr » réussi",
                f"{bilan['choix_ok']} / {bilan['choix']} ({bilan['choix_ok'] / max(bilan['choix'], 1):.0%})",
            )
            st.dataframe(pd.DataFrame(lignes_h), hide_index=True, width="stretch")
            st.caption(
                "Simulation rétroactive : chaque pronostic a été recalculé après coup, avec les seules données "
                "connues avant le match. Ce ne sont pas des pronostics publiés à l'avance. "
                "Réussir souvent n'est pas synonyme de gain : les marchés très probables ont des cotes faibles. "
                "Estimations statistiques, aucune garantie."
            )

nom_comp = st.selectbox("Compétition", COMPETITIONS)
est_ligue = nom_comp in CHAMPIONNATS

if est_ligue:
    df = charger_ligue(CHAMPIONNATS[nom_comp])
elif nom_comp == NOM_LDC:
    df = charger_ldc()
else:
    df = charger_can()

if df is None or len(df) < 100:
    st.error("Impossible de charger les données (vérifiez votre connexion internet).")
    st.stop()

if st.button("🔄 Actualiser les données"):
    st.cache_data.clear()
    st.rerun()
dernier_match = df["Date"].max()
st.caption(
    f"Dernier match enregistré : {dernier_match:%d/%m/%Y}. "
    "Les données sont consultées automatiquement au plus toutes les heures."
)
if est_ligue and (pd.Timestamp.today().normalize() - dernier_match).days > 2:
    st.warning(
        "Des matchs récents peuvent manquer (source des résultats en retard, ou trêve du championnat). "
        "Les pronostics restent calculés sur les données disponibles."
    )

# Modèle, liste des équipes et avertissements selon la compétition
if est_ligue:
    date_ref = pd.Timestamp.today().normalize()
    modele = ajuster_ligue(df, date_ref, DEMI_VIE, LISSAGE)
    derniere_saison = df["Saison"].max()
    df_s = df[df["Saison"] == derniere_saison]
    equipes = sorted(set(df_s["HomeTeam"]) | set(df_s["AwayTeam"]))
else:
    date_ref = df["Date"].max() + pd.Timedelta(days=1)
    if nom_comp == NOM_LDC:
        modele = ajuster_neutre(df, date_ref, LDC_DEMI_VIE, LDC_LISSAGE)
        recentes = sorted(df["Saison"].unique())[-3:]
        d3 = df[df["Saison"].isin(recentes)]
        equipes = sorted(set(d3["HomeTeam"]) | set(d3["AwayTeam"]))
        st.warning(
            "Fiabilité moins vérifiée que pour les 5 championnats : le modèle a été testé sur 189 matchs "
            "de LDC (saison 2025-26), sans comparaison avec les bookmakers. "
            f"Dernier match dans les données : {df['Date'].max():%d/%m/%Y}. "
            "Un club qui n'a jamais joué la LDC dans ces données est traité comme un club moyen."
        )
    else:
        modele = ajuster_neutre(df, date_ref, CAN_DEMI_VIE, CAN_LISSAGE)
        d_can = df[df["tournament"].str.contains("African Cup of Nations", case=False, na=False)
                   & (df["Date"] >= pd.Timestamp("2024-01-01"))]
        equipes = sorted(set(d_can["HomeTeam"]) | set(d_can["AwayTeam"]))
        st.warning(
            "Fiabilité moins vérifiée que pour les 5 championnats : le modèle a été testé sur 100 matchs "
            "de CAN, sans comparaison avec les bookmakers. Les sélections jouent peu de matchs, donc les "
            f"estimations sont plus fragiles. Dernier match dans les données : {df['Date'].max():%d/%m/%Y}."
        )

if len(equipes) < 2:
    st.error("Pas assez d'équipes disponibles dans les données pour cette compétition.")
    st.stop()

col1, col2 = st.columns(2)
dom = col1.selectbox("Équipe 1 (à domicile)" if est_ligue else "Équipe 1", equipes, index=0)
ext = col2.selectbox("Équipe 2 (à l'extérieur)" if est_ligue else "Équipe 2", equipes, index=1)

neutre = False
if not est_ligue:
    neutre = st.checkbox(
        "Match sur terrain neutre",
        value=(nom_comp == NOM_CAN),
        help="Décochez si l'équipe 1 joue vraiment à domicile (pays hôte, par exemple).",
    )

with st.expander("Ajouter les cotes du bookmaker (optionnel)"):
    st.caption("Si les 3 cotes sont remplies, elles sont mélangées au modèle (75 % cotes, 25 % modèle). "
               "Ce mélange a été testé sur les 5 championnats uniquement.")
    k1, kx, k2 = st.columns(3)
    cote_1 = k1.number_input("Cote victoire équipe 1", min_value=0.0, value=0.0, step=0.05)
    cote_x = kx.number_input("Cote nul", min_value=0.0, value=0.0, step=0.05)
    cote_2 = k2.number_input("Cote victoire équipe 2", min_value=0.0, value=0.0, step=0.05)

if dom == ext:
    st.warning("Choisissez deux équipes différentes.")
elif st.button("Calculer le pronostic"):
    bd, be = buts_attendus(modele, dom, ext, neutre)
    pv, pn, pd_, score = repartition(bd, be)

    source = "Modèle statistique seul"
    if cote_1 > 1 and cote_x > 1 and cote_2 > 1:
        brut = [1 / cote_1, 1 / cote_x, 1 / cote_2]
        s = sum(brut)
        pk = [b / s for b in brut]
        pm = [pv, pn, pd_]
        pv, pn, pd_ = [PART_COTES * pk[i] + (1 - PART_COTES) * pm[i] for i in range(3)]
        source = "Mélange cotes du bookmaker + modèle"

    # plus/moins de 1,5 buts (modèle seul)
    lam = bd + be
    p_moins = exp(-lam) * (1 + lam)
    p_plus = 1 - p_moins

    st.subheader(f"{dom} - {ext}")
    st.caption(f"Source des probabilités : {source}")

    c1, c2, c3 = st.columns(3)
    c1.metric(f"Victoire {dom}", f"{pv:.0%}")
    c2.metric("Match nul", f"{pn:.0%}")
    c3.metric(f"Victoire {ext}", f"{pd_:.0%}")

    st.write(f"Buts attendus : **{bd:.2f}** - **{be:.2f}**")
    st.write(f"Score le plus probable : **{score[0]} - {score[1]}**")

    st.markdown("### 🎯 Marchés et niveau de confiance")
    marches = [
        (f"Victoire {dom} (1)", pv),
        ("Match nul (X)", pn),
        (f"Victoire {ext} (2)", pd_),
        (f"{dom} ou nul (1X)", pv + pn),
        (f"Nul ou {ext} (X2)", pn + pd_),
        ("Pas de nul (12)", pv + pd_),
        ("Plus de 1,5 buts", p_plus),
        ("Moins de 1,5 but", p_moins),
    ]
    tableau = pd.DataFrame({
        "Marché": [m[0] for m in marches],
        "Probabilité": [f"{m[1]:.0%}" for m in marches],
        "Cote équivalente": [f"{1 / m[1]:.2f}" for m in marches],
        "Niveau": [niveau(m[1]) for m in marches],
    })
    st.dataframe(tableau, hide_index=True, width="stretch")

    # ----- Choix de PredictAi -----
    st.markdown("### 🤖 Choix de PredictAi")
    meilleur = max(marches, key=lambda m: m[1])
    st.success(
        f"**Choix le plus sûr : {meilleur[0]}**  \n"
        f"Probabilité estimée {meilleur[1]:.0%} | cote équivalente {1 / meilleur[1]:.2f} | {niveau(meilleur[1])}"
    )
    meilleur_1x2 = max(marches[:3], key=lambda m: m[1])
    st.info(
        f"**Résultat le plus probable : {meilleur_1x2[0]}**  \n"
        f"Probabilité estimée {meilleur_1x2[1]:.0%} | cote équivalente {1 / meilleur_1x2[1]:.2f} | {niveau(meilleur_1x2[1])}"
    )
    st.caption(
        "Le choix le plus sûr est le marché le plus probable, souvent un marché large (1X, X2, plus de 1,5 buts) "
        "dont la cote est faible. Estimations statistiques : ce n'est ni un conseil de pari ni une garantie de résultat."
    )

    st.markdown("---")
    st.subheader("📊 Contexte des équipes")

    colA, colB = st.columns(2)
    for col, eq, est_dom in ((colA, dom, True), (colB, ext, False)):
        with col:
            st.markdown(f"**{eq}**")
            lettres, pts, gf, ga, nb = forme(df, eq)
            if nb == 0:
                st.write("Aucun match dans les données.")
                continue
            st.write(f"Forme ({nb} derniers) : **{lettres}** ({pts} pts)")
            st.write(f"Buts marqués/encaissés : **{gf} / {ga}**")
            if est_ligue:
                sl = stats_lieu(df_s, eq, est_dom)
                lieu = "à domicile" if est_dom else "à l'extérieur"
                if sl:
                    st.write(f"Cette saison {lieu} : **{sl[0]} matchs, {sl[1]} pts, {sl[2]} buts pour, {sl[3]} contre**")
                r = repos(df, eq, date_ref)
                if r is not None:
                    st.write(f"Dernier match joué il y a **{r} jours**")
            else:
                st.write(f"Matchs dans les données : **{len(matchs_equipe(df, eq))}**")

    va, nul, vb, lignes = h2h(df, dom, ext)
    st.markdown(f"**Confrontations directes (5 dernières)** : {dom} {va} V, {nul} N, {vb} V {ext}")
    for l in lignes:
        st.write("• " + l)

    if est_ligue:
        st.markdown("**Classement de la saison**")
        tab = classement(df_s)
        st.dataframe(tab.loc[[dom, ext]], width="stretch")
        with st.expander("Voir le classement complet"):
            st.dataframe(tab, width="stretch")

    st.caption(
        f"Basé sur {len(df)} matchs. "
        "Estimations statistiques, aucune garantie de résultat."
    )
