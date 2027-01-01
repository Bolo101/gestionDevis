"""Tests de bout en bout : python -m unittest discover -s tests -v"""

import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import date

TMP = tempfile.mkdtemp()
os.environ["GARAGE_DB_PATH"] = os.path.join(TMP, "test.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module  # noqa: E402
import db as dbm  # noqa: E402
from fiscal import (  # noqa: E402
    compute_action_sociale, compute_chantier_totals, compute_financials, compute_ir,
    compute_tracker, get_tva_effective_since,
)

try:
    import pymupdf
except ImportError:  # pragma: no cover
    pymupdf = None

AN = date.today().year


def pdf_text(data):
    doc = pymupdf.open(stream=data, filetype="pdf")
    return "\n".join(page.get_text() for page in doc)


class Base(unittest.TestCase):
    def setUp(self):
        if os.path.exists(dbm.DB_PATH):
            os.remove(dbm.DB_PATH)
        dbm.init_db()
        self.client = app_module.app.test_client()

    def sql(self, requete, params=()):
        conn = sqlite3.connect(dbm.DB_PATH)
        cur = conn.execute(requete, params)
        conn.commit()
        dernier = cur.lastrowid
        conn.close()
        return dernier

    def chantier(self, nom, jour, pieces=0.0, achat=0.0, mo=0.0, statut="encaisse",
                 solidaire=0, client="Client X", km=None, facture=None):
        cid = self.sql(
            "INSERT INTO chantiers (nom, client, date_creation, date_encaissement, date_facture, "
            "statut, client_nom, solidaire, kilometrage) VALUES (?,?,?,?,?,?,?,?,?)",
            (nom, client, jour, jour if statut == "encaisse" else None, facture or jour, statut,
             client, solidaire, km))
        if pieces:
            self.sql("INSERT INTO pieces (chantier_id, nom, prix_achat, marge_pct, prix_facture) "
                     "VALUES (?,?,?,?,?)", (cid, "Fourniture", achat, 0, pieces))
        if mo:
            self.sql("INSERT INTO main_oeuvre (chantier_id, description, heures, taux_horaire, montant) "
                     "VALUES (?,?,?,?,?)", (cid, "MO", 1, mo, mo))
        return cid

    def set_setting(self, cle, valeur):
        self.sql("UPDATE settings SET value = ? WHERE key = ?", (valeur, cle))


class TestPages(Base):
    def test_toutes_les_pages_se_chargent(self):
        for route in ["/", "/clients", "/charges", "/action-sociale", "/admin",
                      "/chantier/nouveau", "/healthz", "/action-sociale?annee=toutes"]:
            self.assertEqual(self.client.get(route).status_code, 200, route)

    def test_parcours_complet(self):
        r = self.client.post("/clients/ajouter", data={"nom": "Dupont SARL", "ville": "Paris",
                                                       "siret": "12345678900011"})
        self.assertEqual(r.status_code, 302)
        r = self.client.post("/chantier/nouveau", data={
            "nom": "Révision", "client_id": "1", "kilometrage": "128 500"})
        cid = int(r.headers["Location"].rsplit("/", 1)[1])
        self.client.post(f"/chantier/{cid}/piece/ajouter", data={"nom": "Kit", "prix_achat": "100"})
        self.client.post(f"/chantier/{cid}/mo/ajouter", data={
            "description": "Pose", "heures": "2,5", "taux_horaire": "60"})
        page = self.client.get(f"/chantier/{cid}").get_data(as_text=True)
        self.assertIn("128 500 km", page)
        self.assertIn("Dupont SARL", page)

        row = sqlite3.connect(dbm.DB_PATH).execute(
            "SELECT kilometrage, solidaire, statut FROM chantiers WHERE id=?", (cid,)).fetchone()
        self.assertEqual(row, (128500, 0, "devis"))


class TestDocuments(Base):
    @unittest.skipIf(pymupdf is None, "pymupdf absent")
    def test_devis_et_facture(self):
        self.sql("UPDATE entreprise SET nom='Jean Martin', siret='98765432100019', "
                 "tva_intracom='FR12345678901'")
        cid = self.chantier("Révision", date.today().isoformat(), pieces=130, achat=100, mo=165,
                            statut="devis", km=87000)
        r = self.client.get(f"/chantier/{cid}/devis")
        self.assertEqual(r.status_code, 200)
        texte = pdf_text(r.data)
        for attendu in ("DEVIS", "DEV-0001", "87 000 km", "Bon pour accord", "Valable jusqu'au",
                        "Jean Martin", "FR12345678901", "TVA non applicable"):
            self.assertIn(attendu, texte)

        r = self.client.get(f"/chantier/{cid}/facture")
        texte = pdf_text(r.data)
        self.assertIn("FACTURE", texte)
        self.assertIn("FAC-0001", texte)
        self.assertIn("295,00", texte)
        statut = sqlite3.connect(dbm.DB_PATH).execute(
            "SELECT statut FROM chantiers WHERE id=?", (cid,)).fetchone()[0]
        self.assertEqual(statut, "facture")

        # Re-téléchargement : même numéro, pas de nouveau numéro consommé
        self.client.get(f"/chantier/{cid}/facture")
        self.client.get(f"/chantier/{cid}/devis")
        c2 = self.chantier("Autre", date.today().isoformat(), mo=50, statut="devis")
        self.assertIn("FAC-0002", pdf_text(self.client.get(f"/chantier/{c2}/facture").data))

    def test_refus_sans_client(self):
        cid = self.chantier("Sans client", date.today().isoformat(), mo=10, statut="devis", client="")
        r = self.client.get(f"/chantier/{cid}/facture")
        self.assertEqual(r.status_code, 302)

    @unittest.skipIf(pymupdf is None, "pymupdf absent")
    def test_caracteres_exotiques_ne_plantent_pas(self):
        cid = self.chantier("Test ≥ 5 → ok ✓", date.today().isoformat(), pieces=10, achat=5,
                            statut="devis", client="Zoë ★")
        self.assertEqual(self.client.get(f"/chantier/{cid}/devis").status_code, 200)

    @unittest.skipIf(pymupdf is None, "pymupdf absent")
    def test_tva_mixte_sur_le_pdf(self):
        self.set_setting("seuil_tva_vente_base", 100)
        self.set_setting("seuil_tva_vente_majore", 200)
        cid = self.chantier("Dépasse fournitures", f"{AN}-03-01", pieces=250, mo=50)
        texte = pdf_text(self.client.get(f"/chantier/{cid}/facture").data)
        self.assertIn("TVA fournitures (20 %)", texte)
        self.assertIn("TVA main d'œuvre : non applicable", texte)


class TestFiscal(Base):
    def test_cascade_benefice_cotisations_ir(self):
        s = dbm.DEFAULT_SETTINGS
        fin = compute_financials(20000, 40000, 10000, 5000, s)
        self.assertAlmostEqual(fin["benefice"], 45000)
        self.assertAlmostEqual(fin["cotisations"], 45000 * 0.35)
        self.assertAlmostEqual(fin["revenu_imposable"], 45000 - 15750 * 0.92)
        # IR : (30230-11855)*11 % + (30510-30230)*30 % = 2021,25 + 84
        self.assertAlmostEqual(fin["ir"]["impot"], 2105.25, places=2)
        self.assertEqual(fin["ir"]["taux_marginal"], 30.0)
        total = sum(p["pct"] for p in fin["repartition"])
        self.assertAlmostEqual(total, 100.0, places=4)

    def test_ir_parts_et_pertes(self):
        s = dict(dbm.DEFAULT_SETTINGS, ir_nb_parts=2.0)
        ir = compute_ir(60000, s)  # quotient 30 000 -> 11 % sur 18 145 €
        self.assertAlmostEqual(ir["impot"], round((30000 - 11855) * 0.11 * 2, 2), places=2)
        fin = compute_financials(1000, 0, 5000, 0, dbm.DEFAULT_SETTINGS)
        self.assertEqual(fin["cotisations"], 0)
        self.assertEqual(fin["ir"]["impot"], 0)

    def test_tracker_et_charges(self):
        self.chantier("A", f"{AN}-02-01", pieces=1000, achat=600, mo=2000)
        self.sql("INSERT INTO charges (date_charge, libelle, categorie, montant_ht, montant_tva) "
                 "VALUES (?,?,?,?,?)", (f"{AN}-03-01", "Assurance", "Assurances", 400, 80))
        with app_module.app.app_context():
            t = compute_tracker(AN)["fin"]
        self.assertAlmostEqual(t["ca_total"], 3000)
        self.assertAlmostEqual(t["achats"], 600)
        # en franchise : la TVA est un coût (400 + 80)
        self.assertAlmostEqual(t["charges"], 480)
        self.assertAlmostEqual(t["benefice"], 3000 - 600 - 480)
        # assujetti à la TVA (option) : seul le HT est déductible
        self.set_setting("tva_option", 1)
        with app_module.app.app_context():
            self.assertAlmostEqual(compute_tracker(AN)["fin"]["charges"], 400)

    def test_base_facturation(self):
        self.chantier("Facturé", f"{AN}-02-01", mo=500, statut="facture")
        with app_module.app.app_context():
            self.assertAlmostEqual(compute_tracker(AN)["fin"]["ca_total"], 0)
        self.set_setting("ca_base_facturation", 1)
        with app_module.app.app_context():
            self.assertAlmostEqual(compute_tracker(AN)["fin"]["ca_total"], 500)

    def test_reset_ca(self):
        self.chantier("Ancien", f"{AN}-01-10", mo=800)
        with app_module.app.app_context():
            dbm.set_ca_reset_date(date.today())
            self.assertAlmostEqual(compute_tracker(AN)["fin"]["ca_total"], 0)


class TestTva(Base):
    def setUp(self):
        super().setUp()
        self.set_setting("seuil_tva_vente_base", 200)
        self.set_setting("seuil_tva_vente_majore", 400)

    def test_franchissement_seuil_majore_en_cours_d_annee(self):
        ids = [self.chantier(f"C{i}", f"{AN}-0{m}-01", pieces=150) for i, m in enumerate((2, 4, 6), 1)]
        with app_module.app.app_context():
            self.assertFalse(compute_chantier_totals(ids[0])["tva_vente_applicable"])
            self.assertFalse(compute_chantier_totals(ids[1])["tva_vente_applicable"])
            t3 = compute_chantier_totals(ids[2])
            self.assertTrue(t3["tva_vente_applicable"])
            self.assertAlmostEqual(t3["tva_montant"], 30.0)

    def test_seuil_de_base_depasse_l_an_dernier(self):
        self.chantier("N-1 a", f"{AN-1}-03-01", pieces=150)
        self.chantier("N-1 b", f"{AN-1}-09-01", pieces=150)
        cid = self.chantier("N", f"{AN}-01-15", pieces=10)
        with app_module.app.app_context():
            self.assertEqual(get_tva_effective_since("vente", date(AN, 1, 15)), date(AN, 1, 1))
            self.assertAlmostEqual(compute_chantier_totals(cid)["tva_montant"], 2.0)

    def test_chantiers_solidaires_exclus_des_seuils(self):
        for i in range(3):
            self.chantier(f"S{i}", f"{AN}-0{i+2}-01", pieces=500, solidaire=1)
        with app_module.app.app_context():
            self.assertIsNone(get_tva_effective_since("vente", date.today()))
            self.assertAlmostEqual(compute_tracker(AN)["fin"]["ca_total"], 0)

    def test_option_tva(self):
        cid = self.chantier("Petit", f"{AN}-02-01", pieces=100)
        self.set_setting("tva_option", 1)
        with app_module.app.app_context():
            self.assertAlmostEqual(compute_chantier_totals(cid)["tva_montant"], 20.0)


class TestSolidaire(Base):
    def test_exclu_du_ca_mais_dans_action_sociale_et_suivi_client(self):
        self.sql("INSERT INTO clients (nom) VALUES ('Mme Martin')")
        j = f"{AN}-05-10"
        self.chantier("Commercial", j, pieces=300, achat=200, mo=700, client="Mme Martin")
        self.chantier("Solidaire encaissé", j, pieces=100, achat=60, mo=100,
                               solidaire=1, client="Mme Martin", km=150000)
        self.chantier("Solidaire devis", j, mo=200, statut="devis", solidaire=1,
                               client="Mme Martin")
        self.sql("UPDATE chantiers SET client_id = 1 WHERE client_nom = 'Mme Martin'")

        with app_module.app.app_context():
            self.assertAlmostEqual(compute_tracker(AN)["fin"]["ca_total"], 1000)
            self.assertAlmostEqual(compute_tracker(AN)["fin"]["achats"], 200)
            s = compute_action_sociale(AN)
        self.assertEqual(s["nb"], 2)
        self.assertAlmostEqual(s["valeur_ht"], 400)
        self.assertAlmostEqual(s["achats"], 60)
        self.assertAlmostEqual(s["heures"], 2)
        self.assertEqual(s["par_statut"]["encaisse"]["nb"], 1)
        self.assertEqual(s["par_statut"]["devis"]["nb"], 1)

        page = self.client.get("/action-sociale").get_data(as_text=True)
        self.assertIn("Solidaire encaissé", page)
        self.assertIn("Solidaire devis", page)
        self.assertNotIn("Commercial</a>", page)

        suivi = self.client.get("/clients/1").get_data(as_text=True)
        for nom in ("Commercial", "Solidaire encaissé", "Solidaire devis"):
            self.assertIn(nom, suivi)
        self.assertIn("150 000 km", suivi)

        dash = self.client.get("/").get_data(as_text=True)
        self.assertIn("Solidaire encaissé", dash)  # visibles dans la liste
        filtre = self.client.get("/?filtre=commerciaux").get_data(as_text=True)
        self.assertNotIn("Solidaire encaissé", filtre)
        filtre = self.client.get("/?filtre=solidaires").get_data(as_text=True)
        self.assertNotIn("Commercial</a>", filtre)

    def test_bascule_solidaire_sur_la_fiche(self):
        cid = self.chantier("À basculer", f"{AN}-04-01", mo=400)
        self.client.post(f"/chantier/{cid}/infos", data={"nom": "À basculer", "kilometrage": "42000",
                                                        "solidaire": "on"})
        with app_module.app.app_context():
            self.assertAlmostEqual(compute_tracker(AN)["fin"]["ca_total"], 0)
        self.client.post(f"/chantier/{cid}/infos", data={"nom": "À basculer"})
        with app_module.app.app_context():
            self.assertAlmostEqual(compute_tracker(AN)["fin"]["ca_total"], 400)

    def test_statut_encaisse_avec_date(self):
        cid = self.chantier("Devis", f"{AN}-04-01", mo=100, statut="devis")
        self.client.post(f"/chantier/{cid}/statut", data={"statut": "encaisse",
                                                          "date_encaissement": f"{AN}-06-15"})
        row = sqlite3.connect(dbm.DB_PATH).execute(
            "SELECT statut, date_encaissement FROM chantiers WHERE id=?", (cid,)).fetchone()
        self.assertEqual(row, ("encaisse", f"{AN}-06-15"))


class TestAdminEtSecurite(Base):
    def test_parametres_et_flags(self):
        data = {k: str(v) for k, v in dbm.DEFAULT_SETTINGS.items()
                if k in dbm.SETTINGS_LABELS}
        data.update({"cotisation_taux_pct": "40", "ca_base": "facturation", "tva_option": "on"})
        self.client.post("/admin/parametres", data=data)
        with app_module.app.app_context():
            s = dbm.get_settings()
        self.assertEqual(s["cotisation_taux_pct"], 40.0)
        self.assertEqual(s["ca_base_facturation"], 1.0)
        self.assertEqual(s["tva_option"], 1.0)

    def test_purges_et_confirmations(self):
        self.chantier("X", f"{AN}-01-01", mo=10)
        self.client.post("/admin/purger", data={"confirmation": "non"})
        self.assertEqual(sqlite3.connect(dbm.DB_PATH).execute("SELECT COUNT(*) FROM chantiers").fetchone()[0], 1)
        self.client.post("/admin/purger", data={"confirmation": "PURGER"})
        self.assertEqual(sqlite3.connect(dbm.DB_PATH).execute("SELECT COUNT(*) FROM chantiers").fetchone()[0], 0)

    def test_authentification_optionnelle(self):
        app_module.APP_USER, app_module.APP_PASSWORD = "garage", "secret"
        try:
            self.assertEqual(self.client.get("/").status_code, 401)
            self.assertEqual(self.client.get("/healthz").status_code, 200)
            import base64
            bon = {"Authorization": "Basic " + base64.b64encode(b"garage:secret").decode()}
            mauvais = {"Authorization": "Basic " + base64.b64encode(b"garage:faux").decode()}
            self.assertEqual(self.client.get("/", headers=bon).status_code, 200)
            self.assertEqual(self.client.get("/", headers=mauvais).status_code, 401)
        finally:
            app_module.APP_USER = app_module.APP_PASSWORD = None


class TestMigration(unittest.TestCase):
    def test_migration_depuis_la_version_micro_entreprise(self):
        chemin = os.path.join(TMP, "ancienne.db")
        if os.path.exists(chemin):
            os.remove(chemin)
        conn = sqlite3.connect(chemin)
        conn.executescript("""
            CREATE TABLE chantiers (id INTEGER PRIMARY KEY AUTOINCREMENT, nom TEXT NOT NULL, client TEXT,
              date_creation TEXT NOT NULL, date_encaissement TEXT, statut TEXT NOT NULL DEFAULT 'brouillon');
            CREATE TABLE pieces (id INTEGER PRIMARY KEY AUTOINCREMENT, chantier_id INTEGER NOT NULL, nom TEXT NOT NULL,
              prix_achat REAL NOT NULL, marge_pct REAL NOT NULL, prix_facture REAL NOT NULL);
            CREATE TABLE main_oeuvre (id INTEGER PRIMARY KEY AUTOINCREMENT, chantier_id INTEGER NOT NULL, description TEXT,
              heures REAL NOT NULL, taux_horaire REAL NOT NULL, montant REAL NOT NULL);
            CREATE TABLE settings (key TEXT PRIMARY KEY, value REAL NOT NULL);
            CREATE TABLE entreprise (id INTEGER PRIMARY KEY CHECK (id = 1), nom TEXT, mention_statut TEXT,
              nom_commercial TEXT, adresse TEXT, code_postal TEXT, ville TEXT, telephone TEXT, email TEXT,
              siret TEXT, mention_rcs_rm TEXT, iban TEXT, bic TEXT, conditions_paiement TEXT,
              mentions_complementaires TEXT, prefixe_facture TEXT, compteur_facture INTEGER);
            INSERT INTO chantiers (nom, client, date_creation, statut) VALUES ('Vieux', 'Client', '2026-02-02', 'brouillon');
            INSERT INTO pieces (chantier_id, nom, prix_achat, marge_pct, prix_facture) VALUES (1, 'P', 10, 30, 13);
            INSERT INTO settings (key, value) VALUES ('marge_defaut_pct', 25);
            INSERT INTO settings (key, value) VALUES ('ca_reset_date', '1970-01-01');
            INSERT INTO entreprise (id, nom, prefixe_facture, compteur_facture) VALUES (1, 'Ancien Nom', 'F-', 7);
        """)
        conn.commit()
        conn.close()

        ancien = dbm.DB_PATH
        dbm.DB_PATH = type(ancien)(chemin)
        try:
            dbm.init_db()
            conn = sqlite3.connect(chemin)
            self.assertEqual(conn.execute("SELECT statut, solidaire, kilometrage FROM chantiers").fetchone(),
                             ("devis", 0, None))
            self.assertEqual(conn.execute("SELECT nom, compteur_facture, prefixe_devis, compteur_devis "
                                          "FROM entreprise").fetchone(), ("Ancien Nom", 7, "DEV-", 1))
            self.assertEqual(conn.execute("SELECT value FROM settings WHERE key='marge_defaut_pct'").fetchone()[0], 25)
            self.assertIsNone(conn.execute("SELECT 1 FROM settings WHERE key='ca_reset_date'").fetchone())
            self.assertIsNotNone(conn.execute("SELECT 1 FROM settings WHERE key='ir_limite_1'").fetchone())
            conn.close()
        finally:
            dbm.DB_PATH = ancien


if __name__ == "__main__":
    unittest.main()
