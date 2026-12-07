"""Module TCG : telecharge les fichiers Cardmarket (Riftbound), garde l'historique
et detecte les anomalies. Aucune dependance externe. Utilise par monitor.py."""
import csv, json, math, os, statistics, urllib.parse, urllib.request
from datetime import date

BASE = "https://downloads.s3.cardmarket.com/productCatalog/"
FICHIERS = {"pg": "priceGuide/price_guide_22.json",
            "singles": "productList/products_singles_22.json",
            "scelles": "productList/products_nonsingles_22.json"}
HEADERS = {"User-Agent": "Mozilla/5.0 (personal price tracker)"}
HIST_MIN = 30   # jours d'historique propre necessaires avant d'utiliser les statistiques propres


def telecharger(cle):
    req = urllib.request.Request(BASE + FICHIERS[cle], headers=HEADERS)
    return json.loads(urllib.request.urlopen(req, timeout=120).read())


def pos(v):
    return v if isinstance(v, (int, float)) and v > 0 else None


def reference(r):
    """Prix de reference : non-foil si dispo, sinon foil. Renvoie (trend, avg30, low, foil?)."""
    if pos(r.get("trend")):
        return r["trend"], pos(r.get("avg30")), pos(r.get("low")), False
    if pos(r.get("trend-foil")):
        return r["trend-foil"], pos(r.get("avg30-foil")), pos(r.get("low-foil")), True
    return None


def lien(nom):
    return "https://www.cardmarket.com/en/Riftbound/Products/Search?searchString=" + urllib.parse.quote(nom)


def collecter(dossier, seuil_z, off, charger=telecharger):
    """Renvoie (candidates, resume_pour_app). 'candidates' a le meme format que les valeurs boursieres."""
    pg, sg, sl = charger("pg"), charger("singles"), charger("scelles")
    jour = (pg.get("createdAt") or str(date.today()))[:10]
    lignes = {r["idProduct"]: r for r in pg["priceGuides"]}
    info = {}
    for p in sg["products"]:
        info[p["idProduct"]] = {"nom": p["name"], "kind": "carte", "meta": (p["idMetacard"], p["idExpansion"])}
    for p in sl["products"]:
        info[p["idProduct"]] = {"nom": p["name"], "kind": "scelle", "meta": None}
    refs = {i: reference(lignes[i]) for i in info if i in lignes}
    refs = {i: r for i, r in refs.items() if r}
    # --- Produits suivis : tous les scelles + le quart superieur des cartes (seuil calcule, pas fixe)
    vals = sorted(r[0] for i, r in refs.items() if info[i]["kind"] == "carte")
    q75 = vals[int(len(vals) * 0.75)] if vals else 0
    suivis = [i for i, r in refs.items() if info[i]["kind"] == "scelle" or r[0] >= q75]
    # --- Variantes d'une meme carte, classees par prix
    groupes = {}
    for i in suivis:
        m = info[i]["meta"]
        if m:
            groupes.setdefault(m, []).append(i)
    tous = {}
    for i, r in refs.items():
        m = info[i]["meta"]
        if m:
            tous.setdefault(m, []).append((r[0], i))
    # --- Historique (une ligne par produit et par jour, sans ecrasement)
    os.makedirs(dossier, exist_ok=True)
    chemin = os.path.join(dossier, "history.csv")
    hist, deja = {}, False
    if os.path.exists(chemin):
        with open(chemin, newline="", encoding="utf-8") as f:
            for d, i, t in csv.reader(f):
                hist.setdefault(int(i), []).append((d, float(t)))
                deja = deja or d == jour
    if not deja:
        with open(chemin, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            for i in suivis:
                w.writerow([jour, i, round(refs[i][0], 2)])
                hist.setdefault(i, []).append((jour, refs[i][0]))
    # --- Statistiques transversales (cartes avec moyenne 30 jours)
    xs = {i: math.log(refs[i][0] / refs[i][1]) for i in suivis
          if info[i]["kind"] == "carte" and refs[i][1]}
    med = statistics.median(xs.values()) if xs else 0
    mad = statistics.median(abs(x - med) for x in xs.values()) if xs else 0
    cands = []

    def ajouter(i, type_, titre, corps, score):
        nom = info[i]["nom"]
        cands.append({"v": {"symbole": f"tcg:{i}", "nom": nom}, "score": score, "fiche": {"produit": i, "nom": nom, "prix": round(refs[i][0], 2)},
                      "a": {"type": type_, "bar": jour, "lien": lien(nom), "titre": titre, "texte": corps}})

    def contexte(i):
        trend, a30, low, foil = refs[i]
        k = info[i]["kind"]
        txt = f"{info[i]['nom']} ({'scellé' if k == 'scelle' else 'carte'}{', foil' if foil else ''}) : prix tendance {trend:,.2f} €"
        if low:
            txt += f", offre la plus basse {low:,.2f} €"
        if k == "carte":
            m = info[i]["meta"]
            n = len(tous.get(m, []))
            if n > 1:
                rang = sorted(tous[m], reverse=True).index((trend, i)) + 1
                txt += (f". {n} versions de cette carte existent ; celle-ci est la n°{rang} par le prix "
                        "(le catalogue n'indique pas laquelle est une OVN, une signée ou une alternative)")
        return txt

    limite = ("Limite : le prix tendance est un indicateur Cardmarket calculé à partir des ventes et offres, pas "
              "une transaction réelle ; historique collecté depuis le début de ce suivi seulement.")
    for i in suivis:
        trend, a30, low, foil = refs[i]
        fragile = bool(low and trend > 3 * low)   # probable offre isolee : on ne s'y fie pas
        # 1) Ecart anormal du mouvement 30 jours par rapport aux cartes comparables
        if i in xs and mad > 0 and not fragile:
            rz = (xs[i] - med) / (1.4826 * mad)
            if abs(rz) >= seuil_z:
                var = (trend / a30 - 1) * 100
                sens = "hausse" if rz > 0 else "baisse"
                ajouter(i, "mouvement", f"TCG, mouvement inhabituel : {info[i]['nom']}",
                        f"{contexte(i)}.\nMoyenne 30 jours {a30:,.2f} € : {var:+.1f} %. Les cartes comparables "
                        f"évoluent de {(math.exp(med) - 1) * 100:+.1f} % en médiane : cette {sens} s'en écarte de "
                        f"{abs(rz):.1f} écarts robustes.\n{limite}", abs(rz))
        # 2) Statistiques propres au produit, quand l'historique est assez long
        h = hist.get(i, [])
        if len(h) >= HIST_MIN and not fragile:
            prix = [p for _, p in h]
            if trend < min(prix[:-1]):
                ajouter(i, "plus_bas", f"TCG, plus bas collecté : {info[i]['nom']}",
                        f"{contexte(i)}.\nPlus bas des {len(h)} jours de relevés collectés.\n{limite}",
                        1 + (min(prix[:-1]) - trend) / trend)
            elif trend > max(prix[:-1]):
                ajouter(i, "plus_haut", f"TCG, plus haut collecté : {info[i]['nom']}",
                        f"{contexte(i)}.\nPlus haut des {len(h)} jours de relevés collectés.\n{limite}",
                        1 + (trend - max(prix[:-1])) / trend)
    cands = [c for c in cands if c["a"]["type"] not in off]
    cands.sort(key=lambda c: -c["score"])
    garde, compte = [], {}
    for c in cands:   # au plus 4 candidates par type et par jour, pour eviter l'inondation
        compte[c["a"]["type"]] = compte.get(c["a"]["type"], 0) + 1
        if compte[c["a"]["type"]] <= 4:
            garde.append(c)
    cat = []
    for i in info:
        r = lignes.get(i)
        if r and (pos(r.get("trend")) or pos(r.get("trend-foil"))):
            m = info[i]["meta"] or (None, None)
            cat.append([i, info[i]["nom"], m[1], m[0], round(pos(r.get("trend")) or 0, 2),
                        round(pos(r.get("trend-foil")) or 0, 2)])
    with open(os.path.join(dossier, "catalogue.json"), "w", encoding="utf-8") as f:
        json.dump({"maj": jour, "p": cat}, f, ensure_ascii=False, separators=(",", ":"))
    top = sorted((i for i in suivis if info[i]["kind"] == "scelle"), key=lambda i: -refs[i][0])[:12]
    def v7(i):
        h = hist.get(i, [])
        return round((h[-1][1] / h[-8][1] - 1) * 100, 1) if len(h) >= 8 else None
    resume = {"maj": jour, "jours_historique": len({d for h in hist.values() for d, _ in h}),
              "nb_suivis": len(suivis), "seuil_carte": round(q75, 2),
              "scelles": [{"id": i, "nom": info[i]["nom"], "prix": round(refs[i][0], 2), "var_7j": v7(i),
                          "peu_fiable": bool(refs[i][2] and refs[i][0] > 3 * refs[i][2])} for i in top]}
    return garde, resume
