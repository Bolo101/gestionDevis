"""
Gestion des devis et suivi fiscal (entreprise individuelle au régime réel)
===================================================================

Application web locale (Flask + SQLite) permettant à un garagiste exerçant en entreprise
individuelle (EI) au régime réel de :
- gérer ses dossiers (devis -> facture -> encaissement), avec le kilométrage du véhicule,
- saisir fournitures (prix d'achat + marge) et main d'œuvre, et générer devis et factures PDF,
- tenir un carnet clients avec suivi par client,
- saisir ses charges d'exploitation,
- suivre CA, bénéfice, cotisations sociales estimées et impôt sur le revenu (barème progressif),
- voir les seuils de TVA (franchise en base) et du régime réel, la TVA étant appliquée
  automatiquement,
- isoler les commandes « solidaires » : elles ne comptent pas dans le CA et sont suivies dans
  la section « Action sociale ».

Lancement :
    pip install -r requirements.txt
    python app.py
Puis ouvrir http://127.0.0.1:5000
"""

import io
import os
import secrets
from datetime import date

from flask import (
    Flask, Response, flash, redirect, render_template, request, send_file, url_for,
)

from db import (
    CATEGORIES_CHARGES, DEFAULT_SETTINGS, SETTINGS_LABELS, SETTINGS_SCHEMA, STATUT_LABELS,
    STATUTS, close_db, get_ca_reset_date, get_db, get_entreprise, get_settings, init_db,
    save_entreprise, save_setting, set_ca_reset_date,
)
from documents import build_document_pdf
from fiscal import (
    annees_action_sociale, annees_disponibles, compute_action_sociale, compute_chantier_totals,
    compute_tracker, get_charges, get_tva_status_actuel, invalidate_cache, parse_date,
)

app = Flask(__name__)
# Sert uniquement à signer les messages affichés après une action ; à défaut de SECRET_KEY,
# une clé aléatoire est générée à chaque démarrage.
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.teardown_appcontext(close_db)

APP_USER = os.environ.get("APP_USER")
APP_PASSWORD = os.environ.get("APP_PASSWORD")


# ---------------------------------------------------------------------------
# Protection optionnelle par mot de passe (HTTP Basic) et contrôle de santé
# ---------------------------------------------------------------------------
@app.route("/healthz")
def healthz():
    return "ok"


@app.before_request
def verifier_authentification():
    """Si APP_USER et APP_PASSWORD sont définis, toute l'application est protégée."""
    if not (APP_USER and APP_PASSWORD) or request.endpoint == "healthz":
        return None
    auth = request.authorization
    if (auth
            and secrets.compare_digest((auth.username or "").encode(), APP_USER.encode())
            and secrets.compare_digest((auth.password or "").encode(), APP_PASSWORD.encode())):
        return None
    return Response("Authentification requise.", 401,
                    {"WWW-Authenticate": 'Basic realm="Gestion Devis"'})


# ---------------------------------------------------------------------------
# Utilitaires
# ---------------------------------------------------------------------------
def to_float(texte, defaut=0.0):
    try:
        return float(str(texte).strip().replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return defaut


def to_int_or_none(texte):
    try:
        valeur = int(float(str(texte).strip().replace(" ", "").replace(",", ".")))
        return valeur if valeur >= 0 else None
    except (TypeError, ValueError):
        return None


@app.template_filter("euros")
def euros_filter(valeur):
    try:
        return f"{valeur:,.2f} €".replace(",", " ").replace(".", ",")
    except (TypeError, ValueError):
        return "—"


@app.template_filter("pct")
def pct_filter(valeur):
    try:
        return f"{valeur:,.1f} %".replace(",", " ").replace(".", ",")
    except (TypeError, ValueError):
        return "—"


@app.template_filter("euros0")
def euros0_filter(valeur):
    try:
        return f"{valeur:,.0f} €".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


@app.template_filter("num")
def num_filter(valeur):
    """Nombre lisible : virgule décimale, sans zéros inutiles (1,5 ; 3 ; 20)."""
    try:
        return f"{round(float(valeur), 2):g}".replace(".", ",")
    except (TypeError, ValueError):
        return "—"


@app.template_filter("plain")
def plain_filter(valeur):
    """Valeur brute pour un champ de saisie (85000 ; 35 ; 11,5 -> 11.5)."""
    try:
        return f"{float(valeur):.4f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return ""


@app.template_filter("km")
def km_filter(valeur):
    try:
        return f"{int(valeur):,} km".replace(",", " ")
    except (TypeError, ValueError):
        return "—"


@app.template_filter("datefr")
def datefr_filter(valeur):
    d = parse_date(valeur)
    return d.strftime("%d/%m/%Y") if d else (valeur or "—")


@app.context_processor
def injecter_globals():
    return {"statut_labels": STATUT_LABELS, "aujourdhui": date.today()}


def charger_chantier(chantier_id):
    return get_db().execute("SELECT * FROM chantiers WHERE id = ?", (chantier_id,)).fetchone()


# ---------------------------------------------------------------------------
# Tableau de bord
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    year = request.args.get("annee", type=int) or date.today().year
    filtre = request.args.get("filtre", "tous")
    if filtre not in ("tous", "commerciaux", "solidaires"):
        filtre = "tous"

    sql = "SELECT * FROM chantiers"
    if filtre == "commerciaux":
        sql += " WHERE solidaire = 0"
    elif filtre == "solidaires":
        sql += " WHERE solidaire = 1"
    sql += " ORDER BY date_creation DESC, id DESC"
    chantiers = get_db().execute(sql).fetchall()
    chantiers_data = [
        {"chantier": c, "totals": compute_chantier_totals(c["id"], c)} for c in chantiers
    ]

    return render_template(
        "index.html",
        tracker=compute_tracker(year),
        chantiers_data=chantiers_data,
        filtre=filtre,
        annees=annees_disponibles(),
    )


# ---------------------------------------------------------------------------
# Chantiers
# ---------------------------------------------------------------------------
@app.route("/chantier/nouveau", methods=["GET", "POST"])
def chantier_nouveau():
    conn = get_db()
    if request.method == "POST":
        nom = request.form.get("nom", "").strip()
        if not nom:
            flash("Le nom du dossier est obligatoire.", "error")
            return redirect(url_for("chantier_nouveau"))

        client_id = None
        client = {"nom": request.form.get("client", "").strip(), "adresse": "", "code_postal": "",
                  "ville": "", "email": "", "telephone": "", "siret": ""}
        client_id_raw = request.form.get("client_id", "").strip()
        if client_id_raw.isdigit():
            row = conn.execute("SELECT * FROM clients WHERE id = ?", (int(client_id_raw),)).fetchone()
            if row:
                client_id = row["id"]
                client = {k: (row[k] or "") for k in client}

        conn.execute(
            "INSERT INTO chantiers (nom, client, date_creation, statut, client_id, client_nom, "
            "client_adresse, client_code_postal, client_ville, client_email, client_telephone, "
            "client_siret, kilometrage, solidaire) "
            "VALUES (?, ?, ?, 'devis', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (nom, client["nom"], date.today().isoformat(), client_id, client["nom"],
             client["adresse"], client["code_postal"], client["ville"], client["email"],
             client["telephone"], client["siret"],
             to_int_or_none(request.form.get("kilometrage")),
             1 if request.form.get("solidaire") == "on" else 0),
        )
        conn.commit()
        nouveau_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        flash("Dossier créé.", "success")
        return redirect(url_for("chantier_detail", chantier_id=nouveau_id))

    clients = conn.execute("SELECT * FROM clients ORDER BY nom").fetchall()
    return render_template("chantier_nouveau.html", clients=clients)


@app.route("/chantier/<int:chantier_id>")
def chantier_detail(chantier_id):
    chantier = charger_chantier(chantier_id)
    if chantier is None:
        flash("Dossier introuvable.", "error")
        return redirect(url_for("index"))
    clients = get_db().execute("SELECT * FROM clients ORDER BY nom").fetchall()
    return render_template(
        "chantier.html",
        chantier=chantier,
        totals=compute_chantier_totals(chantier_id, chantier),
        settings=get_settings(),
        statuts=STATUTS,
        clients=clients,
    )


@app.route("/chantier/<int:chantier_id>/infos", methods=["POST"])
def chantier_infos(chantier_id):
    nom = request.form.get("nom", "").strip()
    if not nom:
        flash("Le nom du dossier est obligatoire.", "error")
        return redirect(url_for("chantier_detail", chantier_id=chantier_id))
    conn = get_db()
    conn.execute(
        "UPDATE chantiers SET nom = ?, kilometrage = ?, solidaire = ? WHERE id = ?",
        (nom, to_int_or_none(request.form.get("kilometrage")),
         1 if request.form.get("solidaire") == "on" else 0, chantier_id),
    )
    conn.commit()
    flash("Informations du dossier enregistrées.", "success")
    return redirect(url_for("chantier_detail", chantier_id=chantier_id))


@app.route("/chantier/<int:chantier_id>/statut", methods=["POST"])
def chantier_statut(chantier_id):
    statut = request.form.get("statut")
    if statut not in STATUTS:
        flash("Statut invalide.", "error")
        return redirect(url_for("chantier_detail", chantier_id=chantier_id))

    conn = get_db()
    chantier = charger_chantier(chantier_id)
    if chantier is None:
        return redirect(url_for("index"))

    date_enc = chantier["date_encaissement"]
    date_fac = chantier["date_facture"]
    if statut == "encaisse":
        saisie = parse_date(request.form.get("date_encaissement"))
        date_enc = (saisie or parse_date(date_enc) or date.today()).isoformat()
    if statut in ("facture", "encaisse") and not date_fac:
        date_fac = date.today().isoformat()

    conn.execute(
        "UPDATE chantiers SET statut = ?, date_encaissement = ?, date_facture = ? WHERE id = ?",
        (statut, date_enc, date_fac, chantier_id),
    )
    conn.commit()
    flash("Statut mis à jour.", "success")
    return redirect(url_for("chantier_detail", chantier_id=chantier_id))


@app.route("/chantier/<int:chantier_id>/supprimer", methods=["POST"])
def chantier_supprimer(chantier_id):
    conn = get_db()
    conn.execute("DELETE FROM pieces WHERE chantier_id = ?", (chantier_id,))
    conn.execute("DELETE FROM main_oeuvre WHERE chantier_id = ?", (chantier_id,))
    conn.execute("DELETE FROM chantiers WHERE id = ?", (chantier_id,))
    conn.commit()
    flash("Dossier supprimé.", "success")
    return redirect(url_for("index"))


@app.route("/chantier/<int:chantier_id>/client", methods=["POST"])
def chantier_client(chantier_id):
    f = request.form
    nom = f.get("client_nom", "").strip()
    if not nom:
        flash("Le nom du client est obligatoire.", "error")
        return redirect(url_for("chantier_detail", chantier_id=chantier_id))

    valeurs = {k: f.get(f"client_{k}", "").strip()
               for k in ("adresse", "code_postal", "ville", "email", "telephone", "siret")}
    client_id = int(f["client_id"]) if f.get("client_id", "").isdigit() else None
    conn = get_db()

    if f.get("enregistrer_carnet") == "on":
        if client_id:
            conn.execute(
                "UPDATE clients SET nom=?, adresse=?, code_postal=?, ville=?, email=?, "
                "telephone=?, siret=? WHERE id=?",
                (nom, valeurs["adresse"], valeurs["code_postal"], valeurs["ville"],
                 valeurs["email"], valeurs["telephone"], valeurs["siret"], client_id),
            )
        else:
            conn.execute(
                "INSERT INTO clients (nom, adresse, code_postal, ville, email, telephone, siret) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (nom, valeurs["adresse"], valeurs["code_postal"], valeurs["ville"],
                 valeurs["email"], valeurs["telephone"], valeurs["siret"]),
            )
            client_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]

    conn.execute(
        "UPDATE chantiers SET client=?, client_id=?, client_nom=?, client_adresse=?, "
        "client_code_postal=?, client_ville=?, client_email=?, client_telephone=?, "
        "client_siret=? WHERE id=?",
        (nom, client_id, nom, valeurs["adresse"], valeurs["code_postal"], valeurs["ville"],
         valeurs["email"], valeurs["telephone"], valeurs["siret"], chantier_id),
    )
    conn.commit()
    flash("Informations client enregistrées.", "success")
    return redirect(url_for("chantier_detail", chantier_id=chantier_id))


# ---------------------------------------------------------------------------
# Fournitures et main d'œuvre
# ---------------------------------------------------------------------------
@app.route("/chantier/<int:chantier_id>/piece/ajouter", methods=["POST"])
def piece_ajouter(chantier_id):
    nom = request.form.get("nom", "").strip()
    if not nom:
        flash("Le nom de la fourniture est obligatoire.", "error")
        return redirect(url_for("chantier_detail", chantier_id=chantier_id))

    marge_defaut = get_settings()["marge_defaut_pct"]
    prix_achat = to_float(request.form.get("prix_achat"))
    marge_brute = request.form.get("marge_pct", "").strip()
    marge = to_float(marge_brute, marge_defaut) if marge_brute else marge_defaut
    facture_brut = request.form.get("prix_facture", "").strip()
    if facture_brut:
        prix_facture = to_float(facture_brut, prix_achat * (1 + marge / 100.0))
    else:
        prix_facture = prix_achat * (1 + marge / 100.0)

    conn = get_db()
    conn.execute(
        "INSERT INTO pieces (chantier_id, nom, prix_achat, marge_pct, prix_facture) "
        "VALUES (?, ?, ?, ?, ?)",
        (chantier_id, nom, prix_achat, marge, round(prix_facture, 2)),
    )
    conn.commit()
    flash("Fourniture ajoutée.", "success")
    return redirect(url_for("chantier_detail", chantier_id=chantier_id))


@app.route("/piece/<int:piece_id>/supprimer", methods=["POST"])
def piece_supprimer(piece_id):
    conn = get_db()
    row = conn.execute("SELECT chantier_id FROM pieces WHERE id = ?", (piece_id,)).fetchone()
    conn.execute("DELETE FROM pieces WHERE id = ?", (piece_id,))
    conn.commit()
    if row:
        return redirect(url_for("chantier_detail", chantier_id=row["chantier_id"]))
    return redirect(url_for("index"))


@app.route("/chantier/<int:chantier_id>/mo/ajouter", methods=["POST"])
def mo_ajouter(chantier_id):
    heures = to_float(request.form.get("heures"))
    taux = to_float(request.form.get("taux_horaire"))
    montant_brut = request.form.get("montant", "").strip()
    montant = to_float(montant_brut, heures * taux) if montant_brut else heures * taux

    conn = get_db()
    conn.execute(
        "INSERT INTO main_oeuvre (chantier_id, description, heures, taux_horaire, montant) "
        "VALUES (?, ?, ?, ?, ?)",
        (chantier_id, request.form.get("description", "").strip(), heures, taux, round(montant, 2)),
    )
    conn.commit()
    flash("Main d'œuvre ajoutée.", "success")
    return redirect(url_for("chantier_detail", chantier_id=chantier_id))


@app.route("/mo/<int:mo_id>/supprimer", methods=["POST"])
def mo_supprimer(mo_id):
    conn = get_db()
    row = conn.execute("SELECT chantier_id FROM main_oeuvre WHERE id = ?", (mo_id,)).fetchone()
    conn.execute("DELETE FROM main_oeuvre WHERE id = ?", (mo_id,))
    conn.commit()
    if row:
        return redirect(url_for("chantier_detail", chantier_id=row["chantier_id"]))
    return redirect(url_for("index"))


# ---------------------------------------------------------------------------
# Devis et factures (PDF)
# ---------------------------------------------------------------------------
DOCUMENTS = {
    "facture": {"col_numero": "numero_facture", "col_date": "date_facture",
                "col_prefixe": "prefixe_facture", "col_compteur": "compteur_facture",
                "defaut_prefixe": "FAC-"},
    "devis": {"col_numero": "numero_devis", "col_date": "date_devis",
              "col_prefixe": "prefixe_devis", "col_compteur": "compteur_devis",
              "defaut_prefixe": "DEV-"},
}


def attribuer_numero(chantier_id, kind):
    """Attribue (une seule fois) un numéro séquentiel et continu au document du dossier.
    L'incrément du compteur et l'enregistrement du numéro se font dans une même transaction,
    pour ne jamais créer de « trou » dans la numérotation."""
    cfg = DOCUMENTS[kind]
    conn = get_db()
    conn.execute("BEGIN IMMEDIATE")
    try:
        chantier = conn.execute("SELECT * FROM chantiers WHERE id = ?", (chantier_id,)).fetchone()
        if chantier[cfg["col_numero"]]:
            conn.rollback()
            return chantier[cfg["col_numero"]], chantier[cfg["col_date"]]

        ent = conn.execute(
            f"SELECT {cfg['col_prefixe']} AS p, {cfg['col_compteur']} AS c FROM entreprise WHERE id = 1"
        ).fetchone()
        compteur = ent["c"] or 1
        numero = f"{ent['p'] or cfg['defaut_prefixe']}{compteur:04d}"
        aujourdhui = date.today().isoformat()

        conn.execute(f"UPDATE entreprise SET {cfg['col_compteur']} = ? WHERE id = 1", (compteur + 1,))
        conn.execute(
            f"UPDATE chantiers SET {cfg['col_numero']} = ?, {cfg['col_date']} = ? WHERE id = ?",
            (numero, aujourdhui, chantier_id),
        )
        if kind == "facture":
            conn.execute(
                "UPDATE chantiers SET statut = CASE WHEN statut = 'devis' THEN 'facture' ELSE statut END "
                "WHERE id = ?", (chantier_id,),
            )
        conn.commit()
        return numero, aujourdhui
    except Exception:
        conn.rollback()
        raise


def generer_document(chantier_id, kind):
    chantier = charger_chantier(chantier_id)
    if chantier is None:
        flash("Dossier introuvable.", "error")
        return redirect(url_for("index"))
    if not (chantier["client_nom"] or "").strip():
        flash("Renseignez d'abord les informations du client avant de générer le document.", "error")
        return redirect(url_for("chantier_detail", chantier_id=chantier_id))

    numero, date_doc = attribuer_numero(chantier_id, kind)
    invalidate_cache()
    chantier = charger_chantier(chantier_id)
    totals = compute_chantier_totals(chantier_id, chantier)
    pdf = build_document_pdf(
        kind, chantier, totals, get_entreprise(), numero, date_doc,
        validite_jours=get_settings()["devis_validite_jours"],
    )
    return send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                     download_name=f"{numero}.pdf")


@app.route("/chantier/<int:chantier_id>/facture")
def chantier_facture(chantier_id):
    return generer_document(chantier_id, "facture")


@app.route("/chantier/<int:chantier_id>/devis")
def chantier_devis(chantier_id):
    return generer_document(chantier_id, "devis")


# ---------------------------------------------------------------------------
# Clients et suivi client
# ---------------------------------------------------------------------------
@app.route("/clients")
def clients_liste():
    clients = get_db().execute("""
        SELECT cl.*,
          (SELECT COUNT(*) FROM chantiers c WHERE c.client_id = cl.id) AS nb_chantiers,
          (SELECT COUNT(*) FROM chantiers c WHERE c.client_id = cl.id AND c.solidaire = 1) AS nb_solidaires
        FROM clients cl ORDER BY cl.nom COLLATE NOCASE
    """).fetchall()
    return render_template("clients.html", clients=clients)


CHAMPS_CLIENT = ("adresse", "code_postal", "ville", "email", "telephone", "siret", "notes")


@app.route("/clients/ajouter", methods=["POST"])
def clients_ajouter():
    nom = request.form.get("nom", "").strip()
    if not nom:
        flash("Le nom du client est obligatoire.", "error")
        return redirect(url_for("clients_liste"))
    conn = get_db()
    conn.execute(
        "INSERT INTO clients (nom, adresse, code_postal, ville, email, telephone, siret, notes) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (nom, *[request.form.get(c, "").strip() for c in CHAMPS_CLIENT]),
    )
    conn.commit()
    flash("Client ajouté au carnet d'adresses.", "success")
    return redirect(url_for("clients_liste"))


@app.route("/clients/<int:client_id>/modifier", methods=["POST"])
def clients_modifier(client_id):
    nom = request.form.get("nom", "").strip()
    if not nom:
        flash("Le nom du client est obligatoire.", "error")
        return redirect(url_for("clients_liste"))
    conn = get_db()
    conn.execute(
        "UPDATE clients SET nom=?, adresse=?, code_postal=?, ville=?, email=?, telephone=?, "
        "siret=?, notes=? WHERE id=?",
        (nom, *[request.form.get(c, "").strip() for c in CHAMPS_CLIENT], client_id),
    )
    conn.commit()
    flash("Client mis à jour.", "success")
    return redirect(url_for("clients_liste"))


@app.route("/clients/<int:client_id>/supprimer", methods=["POST"])
def clients_supprimer(client_id):
    conn = get_db()
    conn.execute("DELETE FROM clients WHERE id = ?", (client_id,))
    conn.execute("UPDATE chantiers SET client_id = NULL WHERE client_id = ?", (client_id,))
    conn.commit()
    flash("Client supprimé du carnet d'adresses (les dossiers conservent les informations "
          "client déjà saisies).", "success")
    return redirect(url_for("clients_liste"))


@app.route("/clients/<int:client_id>")
def client_suivi(client_id):
    conn = get_db()
    client = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if client is None:
        flash("Client introuvable.", "error")
        return redirect(url_for("clients_liste"))

    # Les chantiers solidaires apparaissent toujours ici, comme les autres
    chantiers = conn.execute(
        "SELECT * FROM chantiers WHERE client_id = ? "
        "OR (client_id IS NULL AND LOWER(client_nom) = LOWER(?)) "
        "ORDER BY date_creation DESC, id DESC",
        (client_id, client["nom"]),
    ).fetchall()

    lignes = []
    synthese = {
        "nb": len(chantiers), "nb_solidaires": 0,
        "encaisse_ht": 0.0, "en_cours_ht": 0.0, "devis_ht": 0.0, "solidaire_ht": 0.0,
        "dernier_km": None,
    }
    for c in chantiers:
        totals = compute_chantier_totals(c["id"], c)
        lignes.append({"chantier": c, "totals": totals})
        if c["kilometrage"] is not None and synthese["dernier_km"] is None:
            synthese["dernier_km"] = c["kilometrage"]  # le plus récent (liste triée)
        if c["solidaire"]:
            synthese["nb_solidaires"] += 1
            synthese["solidaire_ht"] += totals["total_ht"]
        elif c["statut"] == "encaisse":
            synthese["encaisse_ht"] += totals["total_ht"]
        elif c["statut"] == "facture":
            synthese["en_cours_ht"] += totals["total_ht"]
        else:
            synthese["devis_ht"] += totals["total_ht"]

    return render_template("client_suivi.html", client=client, lignes=lignes, synthese=synthese)


# ---------------------------------------------------------------------------
# Charges d'exploitation
# ---------------------------------------------------------------------------
@app.route("/charges")
def charges_liste():
    year = request.args.get("annee", type=int) or date.today().year
    charges = get_charges(year)
    par_categorie = {}
    for c in charges:
        cat = c["categorie"] or "Autres charges"
        par_categorie[cat] = par_categorie.get(cat, 0.0) + c["deductible"]
    return render_template(
        "charges.html",
        year=year,
        annees=annees_disponibles(),
        charges=charges,
        total=sum(c["deductible"] for c in charges),
        par_categorie=sorted(par_categorie.items(), key=lambda kv: -kv[1]),
        categories=CATEGORIES_CHARGES,
        reset_date=get_ca_reset_date(),
    )


@app.route("/charges/ajouter", methods=["POST"])
def charges_ajouter():
    libelle = request.form.get("libelle", "").strip()
    d = parse_date(request.form.get("date_charge")) or date.today()
    if not libelle:
        flash("Le libellé de la charge est obligatoire.", "error")
        return redirect(url_for("charges_liste", annee=d.year))
    conn = get_db()
    conn.execute(
        "INSERT INTO charges (date_charge, libelle, categorie, montant_ht, montant_tva) "
        "VALUES (?, ?, ?, ?, ?)",
        (d.isoformat(), libelle, request.form.get("categorie", "Autres charges"),
         to_float(request.form.get("montant_ht")), to_float(request.form.get("montant_tva"))),
    )
    conn.commit()
    flash("Charge enregistrée.", "success")
    return redirect(url_for("charges_liste", annee=d.year))


@app.route("/charges/<int:charge_id>/supprimer", methods=["POST"])
def charges_supprimer(charge_id):
    conn = get_db()
    row = conn.execute("SELECT date_charge FROM charges WHERE id = ?", (charge_id,)).fetchone()
    conn.execute("DELETE FROM charges WHERE id = ?", (charge_id,))
    conn.commit()
    d = parse_date(row["date_charge"]) if row else None
    flash("Charge supprimée.", "success")
    return redirect(url_for("charges_liste", annee=d.year if d else date.today().year))


# ---------------------------------------------------------------------------
# Action sociale
# ---------------------------------------------------------------------------
@app.route("/action-sociale")
def action_sociale():
    brut = request.args.get("annee", "")
    year = None if brut == "toutes" else (int(brut) if brut.isdigit() else date.today().year)
    return render_template(
        "action_sociale.html",
        synthese=compute_action_sociale(year),
        year=year,
        annees=annees_action_sociale(),
    )


# ---------------------------------------------------------------------------
# Administration
# ---------------------------------------------------------------------------
@app.context_processor
def statut_entreprise():
    reglages = get_settings()
    suivi_km = reglages["suivi_km"] >= 1.0 or get_db().execute(
        "SELECT 1 FROM chantiers WHERE kilometrage IS NOT NULL LIMIT 1").fetchone() is not None
    return {"mode_micro": reglages["regime_micro"] >= 1.0, "suivi_km": suivi_km}


@app.route("/admin")
def admin():
    return render_template(
        "admin.html",
        settings=get_settings(),
        schema=SETTINGS_SCHEMA,
        entreprise=get_entreprise(),
        reset_date=get_ca_reset_date(),
        tva_status=get_tva_status_actuel(),
    )


@app.route("/admin/parametres", methods=["POST"])
def admin_parametres():
    for key in SETTINGS_LABELS:
        brut = request.form.get(key)
        if brut is None:
            continue
        try:
            save_setting(key, float(brut.strip().replace(" ", "").replace(",", ".")))
        except ValueError:
            continue
    save_setting("regime_micro", 1.0 if request.form.get("regime") == "micro" else 0.0)
    save_setting("suivi_km", 1.0 if request.form.get("suivi_km") == "on" else 0.0)
    save_setting("micro_vfl", 1.0 if request.form.get("micro_vfl") == "on" else 0.0)
    save_setting("tva_option", 1.0 if request.form.get("tva_option") == "on" else 0.0)
    save_setting("ca_base_facturation", 1.0 if request.form.get("ca_base") == "facturation" else 0.0)
    get_db().commit()
    flash("Paramètres mis à jour.", "success")
    return redirect(url_for("admin"))


@app.route("/admin/entreprise", methods=["POST"])
def admin_entreprise():
    champs = ("nom", "mention_statut", "nom_commercial", "adresse", "code_postal", "ville",
              "telephone", "email", "siret", "tva_intracom", "mention_rcs_rm", "iban", "bic",
              "conditions_paiement", "mentions_complementaires")
    data = {c: request.form.get(c, "").strip() for c in champs}
    data["prefixe_facture"] = request.form.get("prefixe_facture", "").strip() or "FAC-"
    data["prefixe_devis"] = request.form.get("prefixe_devis", "").strip() or "DEV-"
    save_entreprise(data)
    flash("Informations d'entreprise mises à jour.", "success")
    return redirect(url_for("admin"))


@app.route("/admin/reset_defaults", methods=["POST"])
def admin_reset_defaults():
    for key, valeur in DEFAULT_SETTINGS.items():
        if key not in ("regime_micro", "suivi_km"):  # réinitialiser les taux ne change pas le statut
            save_setting(key, valeur)
    get_db().commit()
    flash("Paramètres réinitialisés aux valeurs par défaut 2026.", "success")
    return redirect(url_for("admin"))


@app.route("/admin/reset_ca", methods=["POST"])
def admin_reset_ca():
    if request.form.get("confirmation") != "RESET":
        flash("Remise à zéro annulée : confirmation incorrecte.", "error")
        return redirect(url_for("admin"))
    set_ca_reset_date(date.today())
    flash("Le compteur de chiffre d'affaires (et de charges) repart de la date du jour. "
          "L'historique est conservé.", "success")
    return redirect(url_for("admin"))


@app.route("/admin/purger", methods=["POST"])
def admin_purger():
    if request.form.get("confirmation") != "PURGER":
        flash("Purge annulée : confirmation incorrecte.", "error")
        return redirect(url_for("admin"))
    conn = get_db()
    conn.execute("DELETE FROM pieces")
    conn.execute("DELETE FROM main_oeuvre")
    conn.execute("DELETE FROM chantiers")
    conn.commit()
    flash("Tous les dossiers ont été supprimés (les compteurs de numérotation sont conservés).",
          "success")
    return redirect(url_for("admin"))


@app.route("/admin/purger_charges", methods=["POST"])
def admin_purger_charges():
    if request.form.get("confirmation") != "PURGER":
        flash("Purge annulée : confirmation incorrecte.", "error")
        return redirect(url_for("admin"))
    conn = get_db()
    conn.execute("DELETE FROM charges")
    conn.commit()
    flash("Toutes les charges ont été supprimées.", "success")
    return redirect(url_for("admin"))


if __name__ == "__main__":
    init_db()
    app.run(
        debug=os.environ.get("FLASK_DEBUG") == "1",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
    )
