"""Calculs métier : chiffre d'affaires, TVA automatique, bénéfice, cotisations, impôt.

Principes :
- Les dossiers « solidaires » sont exclus de tous les calculs d'activité (CA, achats,
  seuils de TVA, bénéfice, cotisations, impôt). Ils sont suivis à part (Action sociale).
- Le CA est reconnu à l'encaissement (par défaut) ou à la facturation (paramètre).
- Bénéfice = CA HT - coût d'achat des fournitures - charges déductibles.
"""

from datetime import date, datetime

from flask import g, has_request_context

from db import get_ca_reset_date, get_db, get_settings


def parse_date(valeur):
    if isinstance(valeur, date):
        return valeur
    try:
        return datetime.fromisoformat(valeur).date()
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Montants d'un chantier
# ---------------------------------------------------------------------------
def get_chantier_ht_amounts(chantier_id):
    """Montants HT bruts d'un dossier, sans TVA.
    Renvoie (total_pieces_facture, total_mo, pieces, mo, total_pieces_achat, total_heures)."""
    conn = get_db()
    pieces = conn.execute(
        "SELECT * FROM pieces WHERE chantier_id = ? ORDER BY id", (chantier_id,)
    ).fetchall()
    mo = conn.execute(
        "SELECT * FROM main_oeuvre WHERE chantier_id = ? ORDER BY id", (chantier_id,)
    ).fetchall()
    return (
        sum(p["prix_facture"] for p in pieces),
        sum(m["montant"] for m in mo),
        pieces,
        mo,
        sum(p["prix_achat"] for p in pieces),
        sum(m["heures"] for m in mo),
    )


# ---------------------------------------------------------------------------
# Entrées de chiffre d'affaires (hors chantiers solidaires)
# ---------------------------------------------------------------------------
def ca_recognition_date(chantier, base_facturation):
    """Date à laquelle un dossier entre dans le CA, ou None s'il n'y est pas encore."""
    statut = chantier["statut"]
    if base_facturation:
        if statut not in ("facture", "encaisse"):
            return None
        return (parse_date(chantier["date_facture"])
                or parse_date(chantier["date_encaissement"])
                or parse_date(chantier["date_creation"]))
    if statut != "encaisse":
        return None
    return parse_date(chantier["date_encaissement"]) or parse_date(chantier["date_creation"])


def invalidate_cache():
    g.pop("_ca_entries", None)


def get_ca_entries():
    """Liste triée des dossiers comptés dans le CA :
    [{id, date, pieces_ht, mo_ht, achats}]. Mise en cache pendant une requête HTTP."""
    if has_request_context() and "_ca_entries" in g:
        return g._ca_entries
    reglages = get_settings()
    # La micro-entreprise déclare toujours le CA encaissé
    base = reglages["ca_base_facturation"] >= 1.0 and reglages["regime_micro"] < 1.0
    rows = get_db().execute("""
        SELECT c.*,
          COALESCE((SELECT SUM(prix_facture) FROM pieces WHERE chantier_id = c.id), 0) AS pieces_ht,
          COALESCE((SELECT SUM(prix_achat)   FROM pieces WHERE chantier_id = c.id), 0) AS achats,
          COALESCE((SELECT SUM(montant) FROM main_oeuvre WHERE chantier_id = c.id), 0) AS mo_ht
        FROM chantiers c
        WHERE c.solidaire = 0
    """).fetchall()
    entries = []
    for c in rows:
        d = ca_recognition_date(c, base)
        if d is None:
            continue
        entries.append({
            "id": c["id"], "date": d,
            "pieces_ht": c["pieces_ht"], "mo_ht": c["mo_ht"], "achats": c["achats"],
        })
    entries.sort(key=lambda e: e["date"])
    if has_request_context():
        g._ca_entries = entries
    return entries


def _entries_categorie(year, categorie, reset_date):
    cle = "pieces_ht" if categorie == "vente" else "mo_ht"
    return [
        (e["date"], e[cle]) for e in get_ca_entries()
        if e["date"].year == year and e["date"] >= reset_date
    ]


# ---------------------------------------------------------------------------
# TVA automatique (franchise en base, art. 293 B du CGI)
# ---------------------------------------------------------------------------
def get_tva_effective_since(categorie, reference_date):
    """Date à partir de laquelle la TVA est due pour la catégorie ("vente" = fournitures,
    "service" = main d'œuvre), ou None si la franchise en base s'applique.

    - option pour la TVA activée : TVA due en permanence ;
    - CA de l'année précédente > seuil de base : TVA due dès le 1er janvier ;
    - CA cumulé de l'année > seuil majoré : TVA due dès la date de dépassement.
    """
    settings = get_settings()
    if settings.get("tva_option", 0.0) >= 1.0:
        return date(1970, 1, 1)

    reset = get_ca_reset_date()
    year = reference_date.year
    seuil_base = settings[f"seuil_tva_{categorie}_base"]
    seuil_majore = settings[f"seuil_tva_{categorie}_majore"]

    precedent = sum(m for _d, m in _entries_categorie(year - 1, categorie, reset))
    if precedent > seuil_base:
        return date(year, 1, 1)

    cumul = 0.0
    for d, montant in _entries_categorie(year, categorie, reset):
        if d > reference_date:
            break
        cumul += montant
        if cumul > seuil_majore:
            return d
    return None


def get_tva_status_actuel():
    today = date.today()
    statut = {}
    for categorie in ("vente", "service"):
        depuis = get_tva_effective_since(categorie, today)
        statut[categorie] = {"applicable": depuis is not None, "depuis": depuis}
    return statut


def est_assujetti_tva(d):
    """Vrai si la TVA s'applique (sur au moins une catégorie) à la date donnée."""
    return any(get_tva_effective_since(c, d) is not None for c in ("vente", "service"))


def document_reference_date(chantier):
    """Date qui sert à déterminer le régime de TVA d'un document."""
    d = parse_date(chantier["date_facture"])
    if d:
        return d
    if chantier["statut"] == "encaisse":
        d = parse_date(chantier["date_encaissement"])
        if d:
            return d
    return date.today()


def compute_chantier_totals(chantier_id, chantier=None):
    conn = get_db()
    settings = get_settings()
    if chantier is None:
        chantier = conn.execute("SELECT * FROM chantiers WHERE id = ?", (chantier_id,)).fetchone()

    pieces_ht, mo_ht, pieces, mo, achats, heures = get_chantier_ht_amounts(chantier_id)
    taux = settings["tva_rate_pct"]
    reference = document_reference_date(chantier) if chantier is not None else date.today()

    vente_depuis = get_tva_effective_since("vente", reference)
    service_depuis = get_tva_effective_since("service", reference)
    tva_vente = vente_depuis is not None
    tva_service = service_depuis is not None

    tva_pieces = round(pieces_ht * taux / 100.0, 2) if tva_vente else 0.0
    tva_mo = round(mo_ht * taux / 100.0, 2) if tva_service else 0.0
    total_ht = pieces_ht + mo_ht

    return {
        "pieces": pieces,
        "mo": mo,
        "total_pieces_achat": achats,
        "total_pieces_facture": pieces_ht,
        "total_mo": mo_ht,
        "total_heures": heures,
        "total_ht": total_ht,
        "tva_montant": tva_pieces + tva_mo,
        "tva_pieces_montant": tva_pieces,
        "tva_mo_montant": tva_mo,
        "total_ttc": total_ht + tva_pieces + tva_mo,
        "tva_rate": taux,
        "tva_vente_applicable": tva_vente,
        "tva_service_applicable": tva_service,
        "tva_applicable": tva_vente or tva_service,
        "marge_brute": pieces_ht - achats,
        "reference_date": reference,
    }


# ---------------------------------------------------------------------------
# Charges
# ---------------------------------------------------------------------------
def get_charges(year):
    """Charges de l'année (postérieures à la remise à zéro), avec montant déductible :
    la TVA est ajoutée au coût tant que l'entreprise n'est pas assujettie à la TVA."""
    reset = get_ca_reset_date()
    rows = get_db().execute(
        "SELECT * FROM charges WHERE substr(date_charge, 1, 4) = ? ORDER BY date_charge DESC, id DESC",
        (str(year),),
    ).fetchall()
    assujetti_cache = {}
    resultat = []
    for r in rows:
        d = parse_date(r["date_charge"])
        if d is None or d < reset:
            continue
        if d not in assujetti_cache:
            assujetti_cache[d] = est_assujetti_tva(d)
        deductible = r["montant_ht"] + (0.0 if assujetti_cache[d] else (r["montant_tva"] or 0.0))
        resultat.append({**dict(r), "deductible": deductible, "tva_recuperable": assujetti_cache[d]})
    return resultat


def total_charges_deductibles(year):
    return sum(c["deductible"] for c in get_charges(year))


# ---------------------------------------------------------------------------
# Impôt sur le revenu
# ---------------------------------------------------------------------------
def compute_ir(revenu_imposable, settings):
    parts = max(settings.get("ir_nb_parts", 1.0), 0.5)
    limites = [settings[f"ir_limite_{i}"] for i in range(1, 5)]
    taux = [settings[f"ir_taux_{i}"] for i in range(1, 6)]
    bornes = [0.0] + limites
    quotient = max(0.0, revenu_imposable) / parts

    tranches = []
    impot_par_part = 0.0
    courante = 0
    for i in range(5):
        bas = bornes[i]
        haut = limites[i] if i < 4 else None
        if haut is not None:
            dans = max(0.0, min(quotient, haut) - bas)
            largeur = max(haut - bas, 1e-9)
            remplissage = min(100.0, dans / largeur * 100.0)
        else:
            dans = max(0.0, quotient - bas)
            remplissage = 100.0 if quotient > bas else 0.0
        impot_tranche = dans * taux[i] / 100.0
        impot_par_part += impot_tranche
        if quotient > bas:
            courante = i
        tranches.append({
            "index": i, "bas": bas, "haut": haut, "taux": taux[i],
            "remplissage": remplissage, "impot_par_part": impot_tranche,
        })

    impot = round(impot_par_part * parts, 2)
    if courante < 4:
        reste_par_part = limites[courante] - quotient
        reste_revenu = max(0.0, reste_par_part) * parts
        prochain_taux = taux[courante + 1]
    else:
        reste_revenu = None
        prochain_taux = None

    return {
        "parts": parts,
        "quotient": quotient,
        "tranches": tranches,
        "tranche_index": courante,
        "taux_marginal": taux[courante],
        "prochain_taux": prochain_taux,
        "reste_revenu": reste_revenu,
        "impot": impot,
        "taux_moyen": (impot / revenu_imposable * 100.0) if revenu_imposable > 0 else 0.0,
    }


def compute_financials(ca_pieces, ca_service, achats, charges, settings):
    """Chaîne complète : CA -> bénéfice -> cotisations -> revenu imposable -> impôt."""
    ca_total = ca_pieces + ca_service
    marge_brute = ca_total - achats
    benefice = marge_brute - charges

    if settings.get("regime_micro", 0.0) >= 1.0:
        return _compute_micro(ca_pieces, ca_service, achats, charges, settings)

    taux_cotis = settings["cotisation_taux_pct"] / 100.0
    non_deductible = settings["cotisations_non_deductibles_pct"] / 100.0
    cotisations = max(0.0, benefice) * taux_cotis
    revenu_net_avant_ir = benefice - cotisations
    cotis_deductibles = cotisations * (1.0 - non_deductible)
    revenu_imposable = max(0.0, benefice - cotis_deductibles)

    ir = compute_ir(revenu_imposable, settings)
    net_apres_ir = revenu_net_avant_ir - ir["impot"]

    reste_benefice = None
    if ir["reste_revenu"] is not None:
        facteur = 1.0 - taux_cotis * (1.0 - non_deductible)
        if facteur > 0:
            reste_benefice = ir["reste_revenu"] / facteur

    return _resultat(ca_pieces, ca_service, achats, charges, cotisations,
                     revenu_imposable, ir, reste_benefice)


def _compute_micro(ca_pieces, ca_service, achats, charges, s):
    """Micro-entreprise : tout est calculé sur le CA encaissé. Les achats et charges
    ne sont pas déductibles, ils ne servent qu'à connaître le reste net réel."""
    ca = ca_pieces + ca_service
    cotisations = (
        ca_pieces * (s["micro_cotis_vente_pct"] + s["micro_cma_vente_pct"])
        + ca_service * (s["micro_cotis_service_pct"] + s["micro_cma_service_pct"])
        + ca * s["micro_cfp_pct"]
    ) / 100.0

    revenu_imposable = 0.0
    for montant, cle in ((ca_pieces, "vente"), (ca_service, "service")):
        # Abattement forfaitaire, avec un minimum de 305 €
        abattement = max(montant * s[f"micro_abattement_{cle}_pct"] / 100.0, min(montant, 305.0))
        revenu_imposable += montant - abattement

    ir = compute_ir(revenu_imposable, s)
    if s["micro_vfl"] >= 1.0:
        ir["impot"] = round((ca_pieces * s["micro_vfl_vente_pct"]
                             + ca_service * s["micro_vfl_service_pct"]) / 100.0, 2)
        ir["taux_moyen"] = ir["impot"] / revenu_imposable * 100.0 if revenu_imposable > 0 else 0.0

    return _resultat(ca_pieces, ca_service, achats, charges, cotisations,
                     revenu_imposable, ir, None)


def _resultat(ca_pieces, ca_service, achats, charges, cotisations,
              revenu_imposable, ir, reste_benefice):
    ca_total = ca_pieces + ca_service
    marge_brute = ca_total - achats
    benefice = marge_brute - charges
    revenu_net_avant_ir = benefice - cotisations
    net_apres_ir = revenu_net_avant_ir - ir["impot"]

    # Répartition de chaque euro de CA (pour la barre de synthèse)
    postes = [
        ("Achats de fournitures", achats, "achats"),
        ("Charges", charges, "charges"),
        ("Cotisations sociales", cotisations, "cotis"),
        ("Impôt sur le revenu", ir["impot"], "impot"),
    ]
    depenses = sum(max(0.0, p[1]) for p in postes)
    denominateur = max(ca_total, depenses)
    net_restant = max(0.0, ca_total - depenses)
    repartition = []
    if denominateur > 0:
        for libelle, montant, css in postes:
            repartition.append({"libelle": libelle, "montant": montant, "css": css,
                                "pct": max(0.0, montant) / denominateur * 100.0})
        repartition.append({"libelle": "Reste net", "montant": net_restant, "css": "net",
                            "pct": net_restant / denominateur * 100.0})

    return {
        "ca_pieces": ca_pieces, "ca_service": ca_service, "ca_total": ca_total,
        "achats": achats, "charges": charges,
        "marge_brute": marge_brute, "benefice": benefice,
        "cotisations": cotisations,
        "cotis_pct_ca": (cotisations / ca_total * 100.0) if ca_total > 0 else 0.0,
        "cotis_pct_benefice": (cotisations / benefice * 100.0) if benefice > 0 else 0.0,
        "revenu_net_avant_ir": revenu_net_avant_ir,
        "revenu_imposable": revenu_imposable,
        "ir": ir,
        "reste_benefice": reste_benefice,
        "net_apres_ir": net_apres_ir,
        "net_pct_ca": (net_apres_ir / ca_total * 100.0) if ca_total > 0 else 0.0,
        "repartition": repartition,
    }


# ---------------------------------------------------------------------------
# Tableau de bord
# ---------------------------------------------------------------------------
def _pct(valeur, seuil):
    return min(100.0, valeur / seuil * 100.0) if seuil else 0.0


def compute_tracker(year=None):
    settings = get_settings()
    reset = get_ca_reset_date()
    today = date.today()
    year = year or today.year

    ca_p = ca_s = achats = 0.0
    for e in get_ca_entries():
        if e["date"].year == year and e["date"] >= reset:
            ca_p += e["pieces_ht"]
            ca_s += e["mo_ht"]
            achats += e["achats"]
    charges = total_charges_deductibles(year)
    fin = compute_financials(ca_p, ca_s, achats, charges, settings)
    ca_total = fin["ca_total"]

    def seuil(valeur, limite):
        return {"seuil": limite, "valeur": valeur, "pct": _pct(valeur, limite),
                "depasse": valeur > limite}

    micro = settings["regime_micro"] >= 1.0
    seuils = {
        "tva_vente_base": seuil(ca_p, settings["seuil_tva_vente_base"]),
        "tva_vente_majore": seuil(ca_p, settings["seuil_tva_vente_majore"]),
        "tva_service_base": seuil(ca_s, settings["seuil_tva_service_base"]),
        "tva_service_majore": seuil(ca_s, settings["seuil_tva_service_majore"]),
        "regime_global": seuil(ca_total, settings["micro_plafond_global" if micro else "seuil_reel_global"]),
        "regime_service": seuil(ca_s, settings["micro_plafond_service" if micro else "seuil_reel_service"]),
    }

    # Projection de fin d'année au rythme actuel (uniquement pour l'année en cours)
    projection = None
    if year == today.year:
        debut = date(year, 1, 1)
        if reset.year == year and reset > debut:
            debut = reset
        ecoules = (today - debut).days + 1
        total_jours = (date(year, 12, 31) - debut).days + 1
        if ecoules >= 30 and total_jours > ecoules:
            f = total_jours / ecoules
            projection = compute_financials(ca_p * f, ca_s * f, achats * f, charges * f, settings)
            projection["facteur"] = f

    return {
        "year": year,
        "fin": fin,
        "seuils": seuils,
        "projection": projection,
        "reset_date": reset,
        "base_facturation": settings["ca_base_facturation"] >= 1.0 and not micro,
        "micro": micro,
        "vfl": micro and settings["micro_vfl"] >= 1.0,
        "tva_status": get_tva_status_actuel(),
    }


def annees_disponibles():
    conn = get_db()
    annees = {date.today().year}
    for sql in (
        "SELECT DISTINCT substr(date_creation, 1, 4) AS a FROM chantiers",
        "SELECT DISTINCT substr(date_charge, 1, 4) AS a FROM charges",
    ):
        for r in conn.execute(sql):
            try:
                annees.add(int(r["a"]))
            except (TypeError, ValueError):
                pass
    return sorted(annees, reverse=True)


# ---------------------------------------------------------------------------
# Action sociale (chantiers solidaires)
# ---------------------------------------------------------------------------
def compute_action_sociale(year=None):
    """Synthèse des dossiers solidaires (tous états confondus). `year=None` : toutes années."""
    sql = """
        SELECT c.*,
          COALESCE((SELECT SUM(prix_facture) FROM pieces WHERE chantier_id = c.id), 0) AS pieces_ht,
          COALESCE((SELECT SUM(prix_achat)   FROM pieces WHERE chantier_id = c.id), 0) AS achats,
          COALESCE((SELECT SUM(montant)  FROM main_oeuvre WHERE chantier_id = c.id), 0) AS mo_ht,
          COALESCE((SELECT SUM(heures)   FROM main_oeuvre WHERE chantier_id = c.id), 0) AS heures
        FROM chantiers c
        WHERE c.solidaire = 1
    """
    params = ()
    if year:
        sql += " AND substr(c.date_creation, 1, 4) = ?"
        params = (str(year),)
    sql += " ORDER BY c.date_creation DESC, c.id DESC"
    rows = get_db().execute(sql, params).fetchall()

    par_statut = {s: {"nb": 0, "valeur_ht": 0.0} for s in ("devis", "facture", "encaisse")}
    chantiers = []
    clients = set()
    achats = heures = valeur = 0.0
    for r in rows:
        total_ht = r["pieces_ht"] + r["mo_ht"]
        statut = r["statut"] if r["statut"] in par_statut else "devis"
        par_statut[statut]["nb"] += 1
        par_statut[statut]["valeur_ht"] += total_ht
        achats += r["achats"]
        heures += r["heures"]
        valeur += total_ht
        nom_client = (r["client_nom"] or r["client"] or "").strip().lower()
        if nom_client:
            clients.add(nom_client)
        chantiers.append({"chantier": r, "total_ht": total_ht})

    return {
        "year": year,
        "nb": len(rows),
        "valeur_ht": valeur,
        "achats": achats,
        "marge_pieces": sum(r["pieces_ht"] for r in rows) - achats,
        "heures": heures,
        "nb_clients": len(clients),
        "par_statut": par_statut,
        "chantiers": chantiers,
    }


def annees_action_sociale():
    annees = {date.today().year}
    for r in get_db().execute(
        "SELECT DISTINCT substr(date_creation, 1, 4) AS a FROM chantiers WHERE solidaire = 1"
    ):
        try:
            annees.add(int(r["a"]))
        except (TypeError, ValueError):
            pass
    return sorted(annees, reverse=True)
