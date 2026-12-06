"""Robot de surveillance : lit watchlist.json, analyse chaque valeur
et envoie les alertes pertinentes sur ntfy. Aucune dependance externe.
Usage : python monitor.py          (mode normal)
        python monitor.py --test   (envoie une notification de test)"""
import json, math, os, statistics, sys, time, urllib.parse, urllib.request
from datetime import datetime, timezone, date

ICI = os.path.dirname(os.path.abspath(__file__))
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


def historique(symbole):
    """Renvoie une liste de (date, cloture) sur ~1 an, sans valeurs vides."""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(symbole) + "?range=1y&interval=1d")
    req = urllib.request.Request(url, headers=HEADERS)
    data = json.loads(urllib.request.urlopen(req, timeout=30).read())
    res = data["chart"]["result"]
    if not res:
        raise ValueError(data["chart"]["error"]["description"])
    r = res[0]
    decalage = r["meta"].get("gmtoffset", 0)
    devise = r["meta"].get("currency", "")
    serie = []
    for ts, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]):
        if c is not None:
            d = datetime.fromtimestamp(ts + decalage, timezone.utc).date()
            serie.append((d, c))
    return serie, devise


def analyser(nom, symbole, serie, devise, sensibilite):
    """Calculs deterministes. Renvoie (resume, liste_alertes)."""
    if len(serie) < 60:
        return f"{nom}: historique trop court ({len(serie)} jours)", []
    dates = [d for d, _ in serie]
    cours = [c for _, c in serie]
    rend = [cours[i] / cours[i - 1] - 1 for i in range(1, len(cours))]
    dernier, ref = rend[-1], rend[:-1]
    sigma = statistics.pstdev(ref)
    moy = statistics.mean(ref)
    z = (dernier - moy) / sigma if sigma > 0 else 0.0
    prix, d_bar = cours[-1], dates[-1]
    haut, bas = max(cours[:-1]), min(cours[:-1])
    seuil = SEUILS.get(sensibilite, 3.0)
    lien = "https://finance.yahoo.com/quote/" + urllib.parse.quote(symbole)
    nb = len(ref)
    base = (f"{nom} : {prix:,.2f} {devise}, {dernier*100:+.2f} % sur la dernière séance "
            f"({d_bar}). Fourchette sur {nb} séances : {bas:,.2f} à {haut:,.2f}.")
    limite = ("Limite : cours Yahoo Finance (source non officielle, "
              "possiblement différé), historique d'environ 1 an.")
    alertes = []
    if abs(z) >= seuil:
        sens = "hausse" if dernier > 0 else "baisse"
        alertes.append({
            "type": "mouvement", "bar": d_bar, "lien": lien,
            "titre": f"Mouvement inhabituel : {nom}",
            "texte": (f"{base}\nUne {sens} de {abs(dernier)*100:.2f} % est {abs(z):.1f} fois "
                      f"l'écart-type habituel de {nom} (±{sigma*100:.2f} % par jour). "
                      f"Rare dans son propre historique.\n{limite}")})
    if prix > haut:
        alertes.append({
            "type": "plus_haut", "bar": d_bar, "lien": lien,
            "titre": f"Plus haut sur 1 an : {nom}",
            "texte": f"{base}\nLe cours dépasse son plus haut des {nb} dernières séances.\n{limite}"})
    if prix < bas:
        alertes.append({
            "type": "plus_bas", "bar": d_bar, "lien": lien,
            "titre": f"Plus bas sur 1 an : {nom}",
            "texte": f"{base}\nLe cours passe sous son plus bas des {nb} dernières séances.\n{limite}"})
    return f"{base} z={z:+.1f}", alertes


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
    jours = (date.fromisoformat(bar) - date.fromisoformat(precedent)).days
    return jours < DELAI_JOURS[type_]


def main():
    sujet = os.environ.get("NTFY_TOPIC", "").strip()
    config = lire_json(os.path.join(ICI, "watchlist.json"), {"valeurs": []})
    etat = lire_json(ETAT, {})
    if "--test" in sys.argv:
        if not sujet:
            sys.exit("NTFY_TOPIC absent : impossible d'envoyer le test.")
        envoyer(sujet, "Test réussi", "Ton assistant peut t'envoyer des notifications.")
        print("Notification de test envoyée.")
    envoyees = 0
    for v in config["valeurs"]:
        try:
            serie, devise = historique(v["symbole"])
            resume, alertes = analyser(v["nom"], v["symbole"], serie, devise,
                                       config.get("sensibilite", "normale"))
            print(resume)
            for a in alertes:
                if deja_envoye(etat, v["symbole"], a["type"], str(a["bar"])):
                    print("   (alerte déjà envoyée, ignorée)", a["type"])
                    continue
                if sujet:
                    envoyer(sujet, a["titre"], a["texte"], a["lien"])
                else:
                    print("   [pas de NTFY_TOPIC] alerte :", a["titre"])
                etat.setdefault(v["symbole"], {})[a["type"]] = str(a["bar"])
                envoyees += 1
        except Exception as e:
            print(f"ECHEC {v['symbole']} : {e}")
        time.sleep(1)
    with open(ETAT, "w", encoding="utf-8") as f:
        json.dump(etat, f, indent=1, ensure_ascii=False)
    print(f"\nTerminé : {envoyees} alerte(s) envoyée(s).")


if __name__ == "__main__":
    main()
