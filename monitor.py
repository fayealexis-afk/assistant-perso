"""Robot de surveillance v2 : analyse chaque valeur de watchlist.json, envoie les
alertes pertinentes sur ntfy et ecrit data/latest.json + data/alertes.json.
Aucune dependance externe. Usage : python monitor.py [--test]"""
import json, os, statistics, sys, xml.etree.ElementTree as ET, time, urllib.parse, urllib.request
from datetime import datetime, timezone, date

ICI = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ICI, "data")
ETAT = os.path.join(ICI, "state.json")
SEUILS = {"haute": 2.5, "normale": 3.0, "basse": 3.5}  # en ecarts-types
DELAI_JOURS = {"mouvement": 3, "plus_haut": 7, "plus_bas": 7}
HEADERS = {"User-Agent": "Mozilla/5.0 (personal portfolio tracker)"}


def lire_json(chemin, defaut):
    try:
        with open(chemin, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return defaut


def ecrire_json(chemin, obj):
    with open(chemin, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)


def historique(symbole):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbole) + "?range=1y&interval=1d")
    req = urllib.request.Request(url, headers=HEADERS)
    data = json.loads(urllib.request.urlopen(req, timeout=30).read())
    res = data["chart"]["result"]
    if not res:
        raise ValueError(data["chart"]["error"]["description"])
    r = res[0]
    decalage = r["meta"].get("gmtoffset", 0)
    serie = []
    for ts, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]):
        if c is not None:
            serie.append((datetime.fromtimestamp(ts + decalage, timezone.utc).date(), c))
    return serie, r["meta"].get("currency", "")


def retirer_jour_incomplet(symbole, serie, aujourdhui):
    """Les cryptos cotent 24h/24 : la barre du jour est incomplete, on l'ignore."""
    if symbole.endswith("-USD") and serie and serie[-1][0] >= aujourdhui:
        return serie[:-1]
    return serie


def variation(cours, n):
    return (cours[-1] / cours[-1 - n] - 1) * 100 if len(cours) > n else None


def analyser(nom, symbole, serie, devise, sensibilite):
    """Calculs deterministes. Renvoie (resume, alertes, fiche)."""
    if len(serie) < 60:
        return f"{nom}: historique trop court ({len(serie)} jours)", [], None
    dates = [d for d, _ in serie]
    cours = [c for _, c in serie]
    rend = [cours[i] / cours[i - 1] - 1 for i in range(1, len(cours))]
    dernier, ref = rend[-1], rend[:-1]
    sigma = statistics.pstdev(ref)
    z = (dernier - statistics.mean(ref)) / sigma if sigma > 0 else 0.0
    prix, d_bar = cours[-1], dates[-1]
    haut, bas = max(cours[:-1]), min(cours[:-1])
    pct = sum(1 for c in cours[:-1] if c < prix) / len(cours[:-1]) * 100
    v7, v30, v90 = variation(cours, 5), variation(cours, 21), variation(cours, 63)
    f = lambda v: f"{v:+.1f} %" if v is not None else "n/a"
    nb = len(ref)
    seuil = SEUILS.get(sensibilite, 3.0)
    lien = "https://finance.yahoo.com/quote/" + urllib.parse.quote(symbole)
    base = (f"{nom} : {prix:,.2f} {devise}, {dernier*100:+.2f} % sur la séance du {d_bar}. "
            f"1 sem. {f(v7)} · 1 mois {f(v30)} · 3 mois {f(v90)}. "
            f"Fourchette sur {nb} séances : {bas:,.2f} à {haut:,.2f} "
            f"(le cours dépasse {pct:.0f} % des clôtures de la période).")
    limite = ("Limite : cours Yahoo Finance (source non officielle, possiblement "
              "différé), historique d'environ 1 an.")
    alertes = []
    if abs(z) >= seuil:
        sens = "hausse" if dernier > 0 else "baisse"
        alertes.append({"type": "mouvement", "bar": d_bar, "lien": lien,
            "titre": f"Mouvement inhabituel : {nom}",
            "texte": (f"{base}\nUne {sens} de {abs(dernier)*100:.2f} % vaut {abs(z):.1f} fois "
                      f"l'écart-type habituel de {nom} (±{sigma*100:.2f} % par jour) : "
                      f"rare dans son propre historique.\n{limite}")})
    if prix > haut:
        alertes.append({"type": "plus_haut", "bar": d_bar, "lien": lien,
            "titre": f"Plus haut sur 1 an : {nom}",
            "texte": f"{base}\nLe cours dépasse son plus haut de la période.\n{limite}"})
    if prix < bas:
        alertes.append({"type": "plus_bas", "bar": d_bar, "lien": lien,
            "titre": f"Plus bas sur 1 an : {nom}",
            "texte": f"{base}\nLe cours passe sous son plus bas de la période.\n{limite}"})
    fiche = {"symbole": symbole, "nom": nom, "devise": devise, "prix": round(prix, 4),
             "date": str(d_bar), "var_jour": round(dernier * 100, 2),
             "var_7j": None if v7 is None else round(v7, 2),
             "var_30j": None if v30 is None else round(v30, 2),
             "var_90j": None if v90 is None else round(v90, 2),
             "plus_haut": round(haut, 4), "plus_bas": round(bas, 4),
             "percentile": round(pct, 1), "z": round(z, 2), "lien": lien}
    return f"{nom}: {prix:,.2f} {devise} ({d_bar}) z={z:+.1f}", alertes, fiche


def envoyer(sujet, titre, texte, lien=None, priorite=3):
    msg = {"topic": sujet, "title": titre, "message": texte, "priority": priorite}
    if lien:
        msg["click"] = lien
    req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(msg).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30).read()


def deja_envoye(etat, symbole, type_, bar):
    precedent = etat.get(symbole, {}).get(type_)
    if not precedent:
        return False
    return (date.fromisoformat(bar) - date.fromisoformat(precedent)).days < DELAI_JOURS[type_]


def gemini(prompt):
    """Appelle Gemini (cle gratuite dans le secret GEMINI_API_KEY). None si indisponible."""
    cle = os.environ.get("GEMINI_API_KEY", "").strip()
    if not cle:
        return None
    modele = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modele}:generateContent"
    corps = {"contents": [{"parts": [{"text": prompt}]}],
             "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}
    req = urllib.request.Request(url, data=json.dumps(corps).encode("utf-8"),
                                 headers={"Content-Type": "application/json", "x-goog-api-key": cle})
    try:
        rep = json.loads(urllib.request.urlopen(req, timeout=60).read())
        return json.loads(rep["candidates"][0]["content"]["parts"][0]["text"])
    except Exception as e:
        print("Gemini indisponible :", e)
        return None


def actualites(nom):
    """Titres recents via Google Actualites (flux RSS public). Peut echouer sans bloquer le robot."""
    url = ("https://news.google.com/rss/search?q=" + urllib.parse.quote(nom + " when:1d")
           + "&hl=fr&gl=FR&ceid=FR:fr")
    req = urllib.request.Request(url, headers=HEADERS)
    racine = ET.fromstring(urllib.request.urlopen(req, timeout=30).read())
    return [{"titre": i.findtext("title") or "", "lien": i.findtext("link") or "",
             "source": i.findtext("source") or "", "date": i.findtext("pubDate") or ""}
            for i in racine.iter("item")][:4]


REGLES = ("Tu es un analyste de marché prudent. Utilise UNIQUEMENT les données fournies, n'invente "
          "aucun chiffre ni événement. Ne présente jamais une corrélation comme une causalité. "
          "Un prix qui baisse n'est pas une opportunité d'achat automatique. Signale les limites "
          "des données. Réponds en français, en JSON.")


def juger(cands, news):
    if not cands and not news:
        return None
    prompt = (REGLES + " Pour chaque alerte candidate (calculée par un code déterministe), décide si elle "
              "mérite une notification (envoyer true/false) et rédige en 2 phrases maximum une explication "
              "et un niveau de confiance (faible, moyenne ou élevée). Pour chaque actualité, indique si elle "
              "est importante pour un investisseur (important true/false) et pourquoi en 1 phrase. "
              'Format : {"alertes":[{"id":0,"envoyer":true,"explication":"","confiance":""}],'
              '"news":[{"id":0,"important":false,"explication":""}]}. Alertes : '
              + json.dumps([{"id": i, **c["fiche"], "type": c["a"]["type"], "detail": c["a"]["texte"][:700]} for i, c in enumerate(cands)],
                           ensure_ascii=False)
              + " Actualités : " + json.dumps([{"id": i, "valeur": n["nom"], "titre": n["titre"],
                                                "source": n["source"], "date": n["date"]}
                                               for i, n in enumerate(news)], ensure_ascii=False))
    return gemini(prompt)


def evaluer(journal, prix, aujourdhui):
    """Suivi de la qualite des alertes : evolution du prix 7 et 30 jours apres chaque alerte."""
    for e in journal:
        p0, p1 = e.get("prix"), prix.get(e["symbole"])
        if not p0 or not p1:
            continue
        age = (aujourdhui - date.fromisoformat(e["envoye"][:10])).days
        for j in (7, 30):
            if age >= j and f"suivi_{j}j" not in e:
                e[f"suivi_{j}j"] = round((p1 / p0 - 1) * 100, 1)


def bilan(journal):
    out = {}
    for e in journal:
        if "suivi_7j" in e:
            o = out.setdefault(e["type"], {"n": 0, "somme": 0.0, "hausse": 0})
            o["n"] += 1
            o["somme"] += e["suivi_7j"]
            o["hausse"] += e["suivi_7j"] > 0
    return {t: {"n": o["n"], "moyenne_7j": round(o["somme"] / o["n"], 1),
                "part_hausse": round(o["hausse"] / o["n"] * 100)} for t, o in out.items()}


def main():
    os.makedirs(DATA, exist_ok=True)
    sujet = os.environ.get("NTFY_TOPIC", "").strip()
    config = lire_json(os.path.join(ICI, "watchlist.json"), {"valeurs": []})
    off = set(config.get("types_off", []))
    etat = lire_json(ETAT, {})
    vus = set(etat.get("_news", []))
    journal = lire_json(os.path.join(DATA, "alertes.json"), [])
    flux = lire_json(os.path.join(DATA, "news.json"), [])
    if "--test" in sys.argv:
        if not sujet:
            sys.exit("NTFY_TOPIC absent : impossible d'envoyer le test.")
        envoyer(sujet, "Test réussi", "Ton assistant peut t'envoyer des notifications.")
        print("Notification de test envoyée.")
    aujourdhui = datetime.now(timezone.utc).date()
    fiches, cands, news, erreurs = [], [], [], []
    for v in config["valeurs"]:
        try:
            serie, devise = historique(v["symbole"])
            serie = retirer_jour_incomplet(v["symbole"], serie, aujourdhui)
            resume, alertes, fiche = analyser(v["nom"], v["symbole"], serie, devise,
                                              config.get("sensibilite", "normale"))
            print(resume)
            if fiche:
                fiches.append(fiche)
            for a in alertes:
                if a["type"] in off or deja_envoye(etat, v["symbole"], a["type"], str(a["bar"])):
                    continue
                cands.append({"v": v, "a": a, "fiche": fiche})
        except Exception as e:
            print(f"ECHEC {v['symbole']} : {e}")
            erreurs.append(v["symbole"])
        try:
            for n in actualites(v["nom"]):
                if n["lien"] and n["lien"] not in vus:
                    vus.add(n["lien"])
                    news.append({**n, "nom": v["nom"], "symbole": v["symbole"]})
        except Exception as e:
            print(f"  actualités indisponibles pour {v['nom']} : {e}")
        time.sleep(1)
    tcg_ko = False
    try:
        import tcg
        tc, resume_tcg = tcg.collecter(os.path.join(DATA, "tcg"),
                                       SEUILS.get(config.get("sensibilite", "normale"), 3.0), off)
        cands += [c for c in tc if not deja_envoye(etat, c["v"]["symbole"], c["a"]["type"], c["a"]["bar"])]
        ecrire_json(os.path.join(DATA, "tcg_latest.json"), resume_tcg)
        print(f"TCG : {resume_tcg['nb_suivis']} produits suivis, {len(tc)} candidate(s).")
    except Exception as e:
        print("TCG indisponible :", e)
        tcg_ko = True
    verdict = juger(cands, news) or {}
    juges = {x.get("id"): x for x in verdict.get("alertes", [])}
    envoyees = 0
    for i, c in enumerate(cands):
        j = juges.get(i)
        if verdict and j and not j.get("envoyer", True):
            print("   jugée peu pertinente par l'IA :", c["a"]["titre"])
            continue
        texte = c["a"]["texte"]
        if j and j.get("explication"):
            texte += f"\nAnalyse IA (confiance {j.get('confiance', 'n/a')}) : {j['explication']}"
        if sujet:
            envoyer(sujet, c["a"]["titre"], texte, c["a"]["lien"])
        else:
            print("   [pas de NTFY_TOPIC] alerte :", c["a"]["titre"])
        etat.setdefault(c["v"]["symbole"], {})[c["a"]["type"]] = str(c["a"]["bar"])
        journal.append({"envoye": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "symbole": c["v"]["symbole"], "type": c["a"]["type"],
                        "titre": c["a"]["titre"], "texte": texte, "lien": c["a"]["lien"],
                        "prix": (c["fiche"] or {}).get("prix")})
        envoyees += 1
    importantes = {x.get("id"): x for x in verdict.get("news", []) if x.get("important")}
    for i, n in enumerate(news):
        if i in importantes and sujet:
            envoyer(sujet, f"Actualité : {n['nom']}", f"{n['titre']}\n{importantes[i].get('explication', '')}", n["lien"])
            envoyees += 1
    flux = (flux + [{k: n[k] for k in ("symbole", "nom", "titre", "lien", "source", "date")} for n in news])[-100:]
    etat["_news"] = list(vus)[-500:]
    prix = {f["symbole"]: f["prix"] for f in fiches}
    for ligne in lire_json(os.path.join(DATA, "tcg", "catalogue.json"), {"p": []})["p"]:
        prix[f"tcg:{ligne[0]}"] = ligne[4] or ligne[5]
    evaluer(journal, prix, aujourdhui)
    ecrire_json(os.path.join(DATA, "bilan.json"), bilan(journal))
    panne = len(erreurs) > len(config["valeurs"]) // 2 or tcg_ko
    if panne and sujet and etat.get("_panne") != str(aujourdhui):
        envoyer(sujet, "Problème technique", "Le robot n'a pas pu récupérer toutes les données aujourd'hui "
                "(cours ou fichiers Cardmarket). Regarde le journal dans l'onglet Actions de GitHub.", priorite=4)
        etat["_panne"] = str(aujourdhui)
    ecrire_json(ETAT, etat)
    ecrire_json(os.path.join(DATA, "alertes.json"), journal[-200:])
    ecrire_json(os.path.join(DATA, "news.json"), flux)
    ecrire_json(os.path.join(DATA, "latest.json"),
                {"maj": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "valeurs": fiches, "erreurs": erreurs})
    print(f"\nTerminé : {len(fiches)} valeur(s), {len(cands)} candidate(s), {len(news)} actualité(s), {envoyees} notification(s).")


if __name__ == "__main__":
    main()
