"""Génération des devis et factures au format PDF (fpdf2)."""

from datetime import date, timedelta

from fpdf import FPDF

from fiscal import parse_date


def T(valeur):
    """Texte sûr pour les polices standard du PDF (cp1252) : évite tout plantage si un
    caractère non supporté est saisi (il est remplacé par « ? »)."""
    if valeur is None:
        return ""
    return str(valeur).encode("cp1252", "replace").decode("cp1252")


def euros(valeur):
    return f"{valeur:,.2f} \u20ac".replace(",", " ").replace(".", ",")


def nombre(valeur):
    return f"{valeur:g}".replace(".", ",")


def date_fr(valeur):
    d = parse_date(valeur)
    return d.strftime("%d/%m/%Y") if d else T(valeur)


def km_fr(valeur):
    return f"{int(valeur):,}".replace(",", " ")


def tronquer(texte, longueur):
    texte = T(texte)
    return texte if len(texte) <= longueur else texte[: max(0, longueur - 3)] + "..."


class DocumentPDF(FPDF):
    def __init__(self, libelle_pied):
        super().__init__(unit="mm", format="A4")
        self.libelle_pied = libelle_pied
        self.core_fonts_encoding = "cp1252"
        self.alias_nb_pages()
        self.set_margins(18, 18, 18)
        self.set_auto_page_break(auto=True, margin=20)

    def footer(self):
        self.set_y(-15)
        self.set_font("Helvetica", size=8)
        self.set_text_color(120, 120, 120)
        self.cell(0, 10, f"{self.libelle_pied} \u2014 Page {self.page_no()}/{{nb}}", align="C")
        self.set_text_color(0, 0, 0)


def build_document_pdf(kind, chantier, totals, entreprise, numero, date_doc, validite_jours=30):
    """kind : "facture" ou "devis". Renvoie le PDF sous forme de bytes."""
    est_devis = kind == "devis"
    titre = "DEVIS" if est_devis else "FACTURE"
    pdf = DocumentPDF(f"{'Devis' if est_devis else 'Facture'} {T(numero)}")
    pdf.add_page()

    # --- En-tête : entreprise (gauche) / titre du document (droite) ---
    nom = T(entreprise.get("nom"))
    if entreprise.get("mention_statut"):
        nom = f"{nom} ({T(entreprise['mention_statut'])})"
    pdf.set_xy(18, 18)
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(110, 8, nom, new_x="LMARGIN", new_y="NEXT")

    pdf.set_font("Helvetica", size=10)
    lignes_entreprise = [
        entreprise.get("nom_commercial"),
        entreprise.get("adresse"),
        f"{entreprise.get('code_postal') or ''} {entreprise.get('ville') or ''}".strip(),
        f"T\u00e9l : {entreprise['telephone']}" if entreprise.get("telephone") else None,
        f"Email : {entreprise['email']}" if entreprise.get("email") else None,
        f"SIRET : {entreprise['siret']}" if entreprise.get("siret") else None,
        f"N\u00b0 TVA intracommunautaire : {entreprise['tva_intracom']}"
        if entreprise.get("tva_intracom") else None,
        entreprise.get("mention_rcs_rm"),
    ]
    for ligne in lignes_entreprise:
        if ligne:
            pdf.set_x(18)
            pdf.cell(110, 5.5, T(ligne), new_x="LMARGIN", new_y="NEXT")
    y_gauche = pdf.get_y()

    pdf.set_xy(130, 18)
    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(62, 8, titre, align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=10)
    droite = [f"N\u00b0 {T(numero)}", f"Date d'\u00e9mission : {date_fr(date_doc)}"]
    if est_devis:
        fin = (parse_date(date_doc) or date.today()) + timedelta(days=int(validite_jours))
        droite.append(f"Valable jusqu'au : {fin.strftime('%d/%m/%Y')}")
    else:
        droite.append(f"Date de la prestation : {date_fr(chantier['date_creation'])}")
    for ligne in droite:
        pdf.set_x(130)
        pdf.cell(62, 5.5, ligne, align="R", new_x="LMARGIN", new_y="NEXT")
    y_droite = pdf.get_y()

    # Sous le plus grand des deux blocs, pour éviter tout chevauchement
    pdf.set_xy(18, max(y_gauche, y_droite) + 6)

    # --- Client ---
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 6, "Client :", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", size=10)
    lignes_client = [
        chantier["client_nom"] or "Client",
        chantier["client_adresse"],
        f"{chantier['client_code_postal'] or ''} {chantier['client_ville'] or ''}".strip(),
        f"Email : {chantier['client_email']}" if chantier["client_email"] else None,
        f"T\u00e9l : {chantier['client_telephone']}" if chantier["client_telephone"] else None,
        f"SIRET : {chantier['client_siret']}" if chantier["client_siret"] else None,
    ]
    for ligne in lignes_client:
        if ligne:
            pdf.cell(0, 5.5, T(ligne), new_x="LMARGIN", new_y="NEXT")

    # --- Objet et kilométrage ---
    pdf.ln(4)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(0, 6, f"Objet : {T(chantier['nom'])}", new_x="LMARGIN", new_y="NEXT")
    if chantier["kilometrage"] is not None:
        pdf.set_font("Helvetica", size=10)
        pdf.cell(0, 5.5, f"Kilom\u00e9trage du v\u00e9hicule : {km_fr(chantier['kilometrage'])} km",
                 new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    # --- Tableau des lignes ---
    col_widths = [95, 20, 35, 24]
    entetes = ["D\u00e9signation", "Qt\u00e9", "PU HT", "Total HT"]

    def entete_tableau():
        pdf.set_font("Helvetica", "B", 9.5)
        pdf.set_fill_color(235, 238, 233)
        for w, h in zip(col_widths, entetes):
            pdf.cell(w, 7, h, border=1, align="C", fill=True)
        pdf.ln()
        pdf.set_font("Helvetica", size=9.5)

    def assurer_place(hauteur=7):
        if pdf.get_y() + hauteur > pdf.page_break_trigger:
            pdf.add_page()
            entete_tableau()

    entete_tableau()
    for p in totals["pieces"]:
        assurer_place()
        pdf.cell(col_widths[0], 7, tronquer(p["nom"], 58), border=1)
        pdf.cell(col_widths[1], 7, "1", border=1, align="C")
        pdf.cell(col_widths[2], 7, euros(p["prix_facture"]), border=1, align="R")
        pdf.cell(col_widths[3], 7, euros(p["prix_facture"]), border=1, align="R")
        pdf.ln()
    for m in totals["mo"]:
        assurer_place()
        suffixe = f" ({nombre(m['heures'])} h x {euros(m['taux_horaire'])}/h)"
        base = T(m["description"]) or "Main d'\u0153uvre"
        libelle = tronquer(base, max(10, 58 - len(suffixe))) + suffixe
        pdf.cell(col_widths[0], 7, libelle, border=1)
        pdf.cell(col_widths[1], 7, nombre(m["heures"]), border=1, align="C")
        pdf.cell(col_widths[2], 7, euros(m["taux_horaire"]), border=1, align="R")
        pdf.cell(col_widths[3], 7, euros(m["montant"]), border=1, align="R")
        pdf.ln()
    if not totals["pieces"] and not totals["mo"]:
        pdf.cell(sum(col_widths), 7, "Aucune ligne saisie sur ce chantier.", border=1)
        pdf.ln()

    assurer_place(40)  # garde le bloc des totaux groupé
    pdf.ln(4)

    # --- Totaux ---
    label_w, val_w = 60, 30
    x_droite = 18 + sum(col_widths) - label_w - val_w
    pdf.set_x(x_droite)
    pdf.set_font("Helvetica", size=10)
    pdf.cell(label_w, 6.5, "Total HT")
    pdf.cell(val_w, 6.5, euros(totals["total_ht"]), align="R", new_x="LMARGIN", new_y="NEXT")

    pdf.set_x(x_droite)
    if totals["tva_vente_applicable"] == totals["tva_service_applicable"]:
        if totals["tva_vente_applicable"]:
            pdf.cell(label_w, 6.5, f"TVA ({totals['tva_rate']:g} %)")
            pdf.cell(val_w, 6.5, euros(totals["tva_montant"]), align="R",
                     new_x="LMARGIN", new_y="NEXT")
        else:
            pdf.set_font("Helvetica", "I", 9)
            pdf.cell(label_w + val_w, 6.5, "TVA non applicable, art. 293 B du CGI",
                     new_x="LMARGIN", new_y="NEXT")
            pdf.set_font("Helvetica", size=10)
    else:
        # Statuts différents selon la catégorie : une ligne de détail pour chacune
        pdf.set_font("Helvetica", size=9)
        pdf.set_x(18)
        for libelle, applicable, montant in (
            ("pi\u00e8ces", totals["tva_vente_applicable"], totals["tva_pieces_montant"]),
            ("main d'\u0153uvre", totals["tva_service_applicable"], totals["tva_mo_montant"]),
        ):
            pdf.set_x(18)
            if applicable:
                pdf.cell(130, 5.5, f"TVA {libelle} ({totals['tva_rate']:g} %)")
                pdf.cell(44, 5.5, euros(montant), align="R", new_x="LMARGIN", new_y="NEXT")
            else:
                pdf.cell(174, 5.5, f"TVA {libelle} : non applicable (art. 293 B du CGI)",
                         new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", size=10)

    pdf.set_x(x_droite)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(label_w, 8, "TOTAL TTC" if est_devis else "TOTAL TTC \u00e0 payer", border="T")
    pdf.cell(val_w, 8, euros(totals["total_ttc"]), border="T", align="R",
             new_x="LMARGIN", new_y="NEXT")
    pdf.ln(8)

    # --- Conditions ---
    pdf.set_font("Helvetica", "B", 10)
    if est_devis:
        pdf.cell(0, 6, "Conditions", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", size=9)
        fin = (parse_date(date_doc) or date.today()) + timedelta(days=int(validite_jours))
        pdf.multi_cell(0, 5, f"Devis valable {int(validite_jours)} jours, soit jusqu'au "
                       f"{fin.strftime('%d/%m/%Y')}. Les prix indiqu\u00e9s sont susceptibles d'\u00eatre "
                       "r\u00e9vis\u00e9s si l'\u00e9tat du v\u00e9hicule r\u00e9v\u00e8le des travaux "
                       "suppl\u00e9mentaires, sous r\u00e9serve de votre accord pr\u00e9alable.",
                       new_x="LMARGIN", new_y="NEXT")
        if entreprise.get("conditions_paiement"):
            pdf.multi_cell(0, 5, f"R\u00e8glement : {T(entreprise['conditions_paiement'])}",
                           new_x="LMARGIN", new_y="NEXT")
        pdf.ln(4)
        # Zone « bon pour accord »
        if pdf.get_y() + 38 > pdf.page_break_trigger:
            pdf.add_page()
        pdf.set_font("Helvetica", "B", 9.5)
        pdf.cell(0, 6, "Bon pour accord \u2014 date et signature du client :",
                 new_x="LMARGIN", new_y="NEXT")
        pdf.rect(18, pdf.get_y() + 1, 85, 28)
        pdf.ln(32)
    else:
        pdf.cell(0, 6, "Conditions de r\u00e8glement", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", size=9)
        if entreprise.get("conditions_paiement"):
            pdf.multi_cell(0, 5, T(entreprise["conditions_paiement"]), new_x="LMARGIN", new_y="NEXT")
        if entreprise.get("iban"):
            texte = f"IBAN : {T(entreprise['iban'])}"
            if entreprise.get("bic"):
                texte += f" - BIC : {T(entreprise['bic'])}"
            pdf.multi_cell(0, 5, texte, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)

    if entreprise.get("mentions_complementaires"):
        pdf.set_font("Helvetica", size=8)
        pdf.multi_cell(0, 4.5, T(entreprise["mentions_complementaires"]),
                       new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())
