"""Accès à la base SQLite : connexion, schéma, migrations et paramètres.

Le chemin de la base se règle avec la variable d'environnement GARAGE_DB_PATH
(utile avec Docker pour la placer sur un volume persistant).
"""

import os
import sqlite3
import sys
from datetime import date
from pathlib import Path

from flask import g

# Dans un exécutable PyInstaller, __file__ pointe vers un dossier temporaire :
# la base doit être placée à côté du .exe.
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent
_ancienne = BASE_DIR / "garage.db"
_nouvelle = BASE_DIR / "gestion.db"
# Une base créée avant le changement de nom reste utilisée telle quelle
_defaut = _ancienne if _ancienne.exists() and not _nouvelle.exists() else _nouvelle
DB_PATH = Path(os.environ.get("GARAGE_DB_PATH") or _defaut)

STATUTS = ["devis", "facture", "encaisse"]
STATUT_LABELS = {"devis": "Devis", "facture": "Facturé", "encaisse": "Encaissé"}

CATEGORIES_CHARGES = [
    "Loyer et charges du local",
    "Assurances",
    "Outillage et équipement",
    "Carburant et déplacements",
    "Fournitures et consommables",
    "Sous-traitance",
    "Téléphone et internet",
    "Comptabilité et frais bancaires",
    "Formation",
    "Autres charges",
]

# ---------------------------------------------------------------------------
# Paramètres modifiables depuis l'administration (valeurs par défaut 2026)
# ---------------------------------------------------------------------------
# Barème de l'impôt sur le revenu : celui des revenus 2026 (impôt payé en 2027), adopté
# définitivement le 18/12/2026 (loi de finances pour 2027, seuils relevés d'environ 2,2 %).
# Pour mémoire, barème des revenus 2025 : 11 600 / 29 579 / 84 577 / 181 917 €.
DEFAULT_SETTINGS = {
    # Marge et TVA
    "marge_defaut_pct": 30.0,
    "tva_rate_pct": 20.0,
    "tva_option": 0.0,            # 1 = option pour la TVA (renonce à la franchise en base)
    "ca_base_facturation": 0.0,   # 0 = CA à l'encaissement, 1 = CA à la facturation

    # Cotisations sociales des travailleurs non salariés (estimation)
    "cotisation_taux_pct": 35.0,
    "cotisations_non_deductibles_pct": 8.0,

    # Impôt sur le revenu
    "ir_nb_parts": 1.0,
    "ir_limite_1": 11855.0, "ir_limite_2": 30230.0,
    "ir_limite_3": 86438.0, "ir_limite_4": 185919.0,
    "ir_taux_1": 0.0, "ir_taux_2": 11.0, "ir_taux_3": 30.0,
    "ir_taux_4": 41.0, "ir_taux_5": 45.0,

    # Franchise en base de TVA (art. 293 B du CGI)
    "seuil_tva_vente_base": 85000.0,
    "seuil_tva_vente_majore": 93500.0,
    "seuil_tva_service_base": 37500.0,
    "seuil_tva_service_majore": 41250.0,

    # Régime réel simplifié (limites 2026-2028 ; au-delà : réel normal)
    "seuil_reel_global": 945000.0,
    "seuil_reel_service": 286000.0,

    # Micro-entreprise (1 = mode micro, 0 = EI au réel)
    "regime_micro": 0.0,
    "suivi_km": 0.0,               # 1 = champ kilométrage (activités liées aux véhicules)
    "micro_cotis_vente_pct": 12.3, "micro_cotis_service_pct": 21.2,
    "micro_cfp_pct": 0.3,          # formation professionnelle, artisan
    "micro_cma_vente_pct": 0.22, "micro_cma_service_pct": 0.48,  # chambre de métiers
    "micro_abattement_vente_pct": 71.0, "micro_abattement_service_pct": 50.0,
    "micro_vfl": 0.0,              # 1 = versement libératoire
    "micro_vfl_vente_pct": 1.0, "micro_vfl_service_pct": 1.7,
    "micro_plafond_global": 203100.0, "micro_plafond_service": 83600.0,

    # Devis
    "devis_validite_jours": 30.0,
}

SETTINGS_SCHEMA = [
    ("Marge et TVA", [
        ("marge_defaut_pct", "Marge par défaut sur les fournitures", "%"),
        ("tva_rate_pct", "Taux de TVA appliqué une fois la franchise dépassée", "%"),
    ]),
    ("Cotisations sociales (estimation)", [
        ("cotisation_taux_pct",
         "Taux global estimé des cotisations et contributions sociales (% du bénéfice avant cotisations)", "%"),
        ("cotisations_non_deductibles_pct",
         "Part des cotisations non déductible du revenu imposable (CSG non déductible, CRDS)", "%"),
    ]),
    ("Impôt sur le revenu (barème par part de quotient familial)", [
        ("ir_nb_parts", "Nombre de parts de quotient familial", "parts"),
        ("ir_limite_1", "Tranche 1 : jusqu'à", "€"), ("ir_taux_1", "Tranche 1 : taux", "%"),
        ("ir_limite_2", "Tranche 2 : jusqu'à", "€"), ("ir_taux_2", "Tranche 2 : taux", "%"),
        ("ir_limite_3", "Tranche 3 : jusqu'à", "€"), ("ir_taux_3", "Tranche 3 : taux", "%"),
        ("ir_limite_4", "Tranche 4 : jusqu'à", "€"), ("ir_taux_4", "Tranche 4 : taux", "%"),
        ("ir_taux_5", "Tranche 5 (au-delà) : taux", "%"),
    ]),
    ("Franchise en base de TVA", [
        ("seuil_tva_vente_base", "Seuil de base : vente de fournitures", "€"),
        ("seuil_tva_vente_majore", "Seuil majoré : vente de fournitures", "€"),
        ("seuil_tva_service_base", "Seuil de base : main d'œuvre / services", "€"),
        ("seuil_tva_service_majore", "Seuil majoré : main d'œuvre / services", "€"),
    ]),
    ("Régime réel simplifié", [
        ("seuil_reel_global", "Limite du réel simplifié : CA global (vente de marchandises)", "€"),
        ("seuil_reel_service", "Limite du réel simplifié : dont prestations de services", "€"),
    ]),
    ("Micro-entreprise (mode micro uniquement)", [
        ("micro_cotis_vente_pct", "Cotisations sur la vente de fournitures", "% du CA"),
        ("micro_cotis_service_pct", "Cotisations sur la main d'œuvre", "% du CA"),
        ("micro_cfp_pct", "Contribution à la formation professionnelle", "% du CA"),
        ("micro_cma_vente_pct", "Taxe chambre de métiers : vente", "% du CA"),
        ("micro_cma_service_pct", "Taxe chambre de métiers : services", "% du CA"),
        ("micro_abattement_vente_pct", "Abattement fiscal : vente", "%"),
        ("micro_abattement_service_pct", "Abattement fiscal : services", "%"),
        ("micro_vfl_vente_pct", "Versement libératoire : vente", "% du CA"),
        ("micro_vfl_service_pct", "Versement libératoire : services", "% du CA"),
        ("micro_plafond_global", "Plafond micro : CA global", "€"),
        ("micro_plafond_service", "Plafond micro : dont services", "€"),
    ]),
    ("Devis", [
        ("devis_validite_jours", "Durée de validité des devis", "jours"),
    ]),
]

SETTINGS_LABELS = {
    key: (label, unit)
    for _titre, champs in SETTINGS_SCHEMA
    for key, label, unit in champs
}

# Colonnes ajoutées au fil des versions : (table -> {colonne: définition SQL})
MIGRATIONS = {
    "chantiers": {
        "client_id": "INTEGER",
        "client_nom": "TEXT",
        "client_adresse": "TEXT",
        "client_code_postal": "TEXT",
        "client_ville": "TEXT",
        "client_email": "TEXT",
        "client_telephone": "TEXT",
        "client_siret": "TEXT",
        "numero_facture": "TEXT",
        "date_facture": "TEXT",
        "numero_devis": "TEXT",
        "date_devis": "TEXT",
        "kilometrage": "INTEGER",
        "solidaire": "INTEGER NOT NULL DEFAULT 0",
    },
    "entreprise": {
        "tva_intracom": "TEXT",
        "prefixe_devis": "TEXT DEFAULT 'DEV-'",
        "compteur_devis": "INTEGER DEFAULT 1",
    },
}


# ---------------------------------------------------------------------------
# Connexion
# ---------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(exception=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


# ---------------------------------------------------------------------------
# Schéma et migrations
# ---------------------------------------------------------------------------
def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS chantiers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nom TEXT NOT NULL,
            client TEXT,
            date_creation TEXT NOT NULL,
            date_encaissement TEXT,
            statut TEXT NOT NULL DEFAULT 'devis',
            client_id INTEGER,
            client_nom TEXT,
            client_adresse TEXT,
            client_code_postal TEXT,
            client_ville TEXT,
            client_email TEXT,
            client_telephone TEXT,
            client_siret TEXT,
            numero_facture TEXT,
            date_facture TEXT,
            numero_devis TEXT,
            date_devis TEXT,
            kilometrage INTEGER,
            solidaire INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pieces (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chantier_id INTEGER NOT NULL,
            nom TEXT NOT NULL,
            prix_achat REAL NOT NULL,
            marge_pct REAL NOT NULL,
            prix_facture REAL NOT NULL,
            FOREIGN KEY (chantier_id) REFERENCES chantiers (id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS main_oeuvre (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chantier_id INTEGER NOT NULL,
            description TEXT,
            heures REAL NOT NULL,
            taux_horaire REAL NOT NULL,
            montant REAL NOT NULL,
            FOREIGN KEY (chantier_id) REFERENCES chantiers (id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value REAL NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nom TEXT NOT NULL,
            adresse TEXT,
            code_postal TEXT,
            ville TEXT,
            email TEXT,
            telephone TEXT,
            siret TEXT,
            notes TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS entreprise (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            nom TEXT,
            mention_statut TEXT,
            nom_commercial TEXT,
            adresse TEXT,
            code_postal TEXT,
            ville TEXT,
            telephone TEXT,
            email TEXT,
            siret TEXT,
            mention_rcs_rm TEXT,
            iban TEXT,
            bic TEXT,
            conditions_paiement TEXT,
            mentions_complementaires TEXT,
            prefixe_facture TEXT,
            compteur_facture INTEGER,
            tva_intracom TEXT,
            prefixe_devis TEXT DEFAULT 'DEV-',
            compteur_devis INTEGER DEFAULT 1
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS charges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date_charge TEXT NOT NULL,
            libelle TEXT NOT NULL,
            categorie TEXT,
            montant_ht REAL NOT NULL,
            montant_tva REAL NOT NULL DEFAULT 0
        )
    """)

    # Migration douce d'une base créée par une version précédente
    for table, colonnes in MIGRATIONS.items():
        existantes = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for colonne, definition in colonnes.items():
            if colonne not in existantes:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {colonne} {definition}")
    # L'ancien statut « brouillon » devient « devis »
    conn.execute("UPDATE chantiers SET statut = 'devis' WHERE statut = 'brouillon'")
    # Ancienne valeur texte parasite d'une version antérieure
    conn.execute("DELETE FROM settings WHERE key = 'ca_reset_date'")

    for key, value in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, value))

    conn.execute(
        """
        INSERT OR IGNORE INTO entreprise (
            id, nom, mention_statut, nom_commercial, adresse, code_postal, ville,
            telephone, email, siret, mention_rcs_rm, iban, bic, conditions_paiement,
            mentions_complementaires, prefixe_facture, compteur_facture,
            tva_intracom, prefixe_devis, compteur_devis
        ) VALUES (1, ?, ?, '', ?, '', '', '', '', '', ?, '', '', ?, ?, 'FAC-', 1, '', 'DEV-', 1)
        """,
        (
            "Nom Prénom",
            "EI",
            "Adresse à compléter",
            "RM / RCS : à compléter",
            "Paiement à réception de facture",
            "En cas de retard de paiement : pénalités au taux de 3 fois le taux d'intérêt légal "
            "+ indemnité forfaitaire de 40 € pour frais de recouvrement (art. L441-10 du Code de commerce).",
        ),
    )
    # Bases migrées : si la valeur par défaut des nouvelles colonnes n'a pas été posée
    conn.execute("UPDATE entreprise SET prefixe_devis = 'DEV-' WHERE prefixe_devis IS NULL")
    conn.execute("UPDATE entreprise SET compteur_devis = 1 WHERE compteur_devis IS NULL")
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Paramètres
# ---------------------------------------------------------------------------
def get_settings():
    """Paramètres numériques sous forme de dict {clé: float}. Les clés manquantes
    retombent sur la valeur par défaut."""
    rows = get_db().execute("SELECT key, value FROM settings").fetchall()
    settings = dict(DEFAULT_SETTINGS)
    for row in rows:
        try:
            settings[row["key"]] = float(row["value"])
        except (TypeError, ValueError):
            continue
    return settings


def save_setting(key, value):
    get_db().execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_ca_reset_date():
    row = get_db().execute("SELECT value FROM settings WHERE key = 'ca_reset_date_ts'").fetchone()
    if row is None:
        return date(1970, 1, 1)
    try:
        return date.fromordinal(int(row["value"]))
    except (ValueError, OverflowError):
        return date(1970, 1, 1)


def set_ca_reset_date(d):
    save_setting("ca_reset_date_ts", d.toordinal())
    get_db().commit()


# ---------------------------------------------------------------------------
# Entreprise
# ---------------------------------------------------------------------------
ENTREPRISE_CHAMPS = [
    "nom", "mention_statut", "nom_commercial", "adresse", "code_postal", "ville",
    "telephone", "email", "siret", "tva_intracom", "mention_rcs_rm", "iban", "bic",
    "conditions_paiement", "mentions_complementaires", "prefixe_facture", "prefixe_devis",
]


def get_entreprise():
    row = get_db().execute("SELECT * FROM entreprise WHERE id = 1").fetchone()
    return dict(row) if row else {}


def save_entreprise(data):
    clause = ", ".join(f"{c} = ?" for c in ENTREPRISE_CHAMPS)
    valeurs = [data.get(c, "") for c in ENTREPRISE_CHAMPS]
    conn = get_db()
    conn.execute(f"UPDATE entreprise SET {clause} WHERE id = 1", valeurs)
    conn.commit()