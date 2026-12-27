# Suivi Garage — Entreprise individuelle (régime réel)

Application web locale (Python / Flask / SQLite) pour un garagiste exerçant en **entreprise
individuelle (EI) au régime réel** : chantiers, devis et factures PDF, charges, suivi du chiffre
d'affaires, du bénéfice, des cotisations sociales et de l'impôt sur le revenu, seuils de TVA
appliqués automatiquement, et une section **Action sociale** pour les commandes solidaires.

> Cette version remplace la version « micro-entreprise ». Les plafonds et taux forfaitaires de la
> micro-entreprise n'existent plus : en EI au réel, les cotisations et l'impôt portent sur le
> **bénéfice** (CA − achats − charges), pas sur le CA.

## Lancement

### En local
```bash
python -m venv venv && source venv/bin/activate    # Windows : venv\Scripts\activate
pip install -r requirements.txt
python app.py                                      # http://127.0.0.1:5000
```
La base `garage.db` est créée au premier lancement. Variables facultatives : `GARAGE_DB_PATH`
(emplacement de la base), `HOST`, `PORT`, `SECRET_KEY`, `APP_USER` / `APP_PASSWORD`.

### Avec Docker
```bash
cp .env.example .env        # puis adaptez-le (mot de passe notamment)
docker compose up -d --build
```
Ouvrez http://127.0.0.1:5000. La base vit dans le volume `garage_data` (montée sur `/data`) :
elle survit aux mises à jour. Sauvegarde :
`docker compose cp garage:/data/garage.db ./sauvegarde-garage.db`.

**Sécurité** : l'application n'a pas de comptes utilisateurs. Par défaut, `docker-compose.yml`
la publie uniquement sur `127.0.0.1`. Si vous l'ouvrez sur votre réseau, renseignez `APP_USER` et
`APP_PASSWORD` (authentification HTTP Basic) et placez-la derrière HTTPS (reverse proxy).

### Mise à jour depuis la version micro-entreprise
Placez votre ancien `garage.db` à côté de `app.py` (ou pointez `GARAGE_DB_PATH` dessus) : la
migration est automatique, sans perte. Les chantiers « brouillon » deviennent des « devis ».

## Fonctionnalités

- **Chantiers** : états *Devis → Facturé → Encaissé*, **kilométrage du véhicule**, pièces
  (prix d'achat + marge, prix facturé calculé ou saisi), main d'œuvre (heures × taux ou montant),
  totaux HT/TVA/TTC.
- **Devis et factures PDF** : numérotation séquentielle continue distincte (DEV-0001 /
  FAC-0001), kilométrage, mentions légales, zone « bon pour accord » sur les devis, validité
  configurable. Le numéro et la date sont figés à la première génération.
- **Clients** : carnet d'adresses, sélection automatique sur un chantier, et **suivi client**
  (tous les chantiers du client, solidaires inclus, montants, dernier kilométrage).
- **Commandes solidaires** : case à cocher sur le chantier. Elles passent par les mêmes états
  (devis, facturé, encaissé) mais **ne comptent pas dans le CA** (ni dans les seuils de TVA, le
  bénéfice, les cotisations, l'impôt). Elles sont synthétisées dans **Action sociale** (nombre,
  valeur HT par état, coût des pièces, heures, clients concernés) et restent visibles dans le
  suivi client et la liste des chantiers (filtre *Solidaires*).
- **Charges** : saisie des dépenses d'exploitation par catégorie (assurance, loyer, outillage…).
- **Tableau de bord** : CA, achats et charges, bénéfice, cotisations (part du CA et du bénéfice),
  impôt estimé, reste net, répartition de chaque euro de CA, **barème de l'impôt par tranche**
  (reste avant la tranche suivante, projection de fin d'année), seuils de TVA et du réel simplifié.
- **TVA automatique** : franchise en base tant que les seuils ne sont pas dépassés, TVA appliquée
  ensuite sans intervention (voir plus bas). Une option permet de choisir la TVA d'office.
- **Administration** : tous les paramètres (marge, TVA, cotisations, barème IR, seuils), informations
  d'entreprise des documents, remise à zéro du CA, purge des chantiers, purge des charges.

## Règles de calcul

| Élément | Calcul |
|---|---|
| CA | Somme HT des chantiers encaissés (ou facturés, au choix en administration), hors solidaires |
| Bénéfice | CA − coût d'achat des pièces − charges déductibles |
| Cotisations | Bénéfice × taux global estimé (0 si bénéfice négatif) |
| Revenu imposable | Bénéfice − cotisations × (1 − part non déductible) |
| Impôt | Barème progressif appliqué au revenu imposable ÷ nombre de parts, × parts |
| Charges et TVA | En franchise, la TVA payée sur une charge est un coût ; si assujetti, seul le HT est déduit |
| TVA (art. 293 B CGI) | CA N-1 > seuil de base → TVA dès le 1er janvier ; CA cumulé > seuil majoré → TVA dès la date de dépassement ; calculé séparément pour les pièces et la main d'œuvre |

## Valeurs par défaut (modifiables) et sources

| Paramètre | Valeur | Remarque |
|---|---|---|
| Barème IR (par part) | 0 % jusqu'à 11 855 € · 11 % jusqu'à 30 230 € · 30 % jusqu'à 86 438 € · 41 % jusqu'à 185 919 € · 45 % au-delà | Revenus 2026, adopté le 18/12/2026 (loi de finances pour 2027). Vérifiez la promulgation. Revenus 2025 : 11 600 / 29 579 / 84 577 / 181 917 € |
| Réel simplifié | 945 000 € (global) · 286 000 € (services) | BOFiP, valable 2026-2028 |
| Franchise de TVA | 85 000 € / 93 500 € (vente) · 37 500 € / 41 250 € (services) | Art. 293 B du CGI |
| Cotisations sociales | **35 % du bénéfice** | **Estimation** : la fourchette courante est de 30 à 45 % selon le bénéfice et la situation. Calez ce taux sur vos appels de cotisations réels |
| Marge sur pièces | 30 % | |

## Limites à connaître

- Les montants de cotisations et d'impôt sont des **estimations** : pas de cotisations minimales, de
  cotisations de début d'activité, d'ACRE, de décote, de plafonnement du quotient familial ni des
  autres revenus du foyer.
- L'application calcule la TVA des documents mais **ne tient pas la comptabilité de TVA**
  (TVA collectée / déductible, déclarations CA3/CA12).
- Pas d'amortissements, de stocks ni de comptabilité d'engagement complète.
- **Commandes solidaires** : l'outil les exclut du CA comme demandé. Si elles donnent lieu à de
  vrais encaissements, leur traitement comptable et fiscal doit être confirmé avec votre
  expert-comptable.
- Ne remplace pas un expert-comptable : vérifiez seuils et taux, qui évoluent chaque année.

## Tests
```bash
pip install pymupdf        # facultatif : vérifie aussi le contenu des PDF
python -m unittest discover -s tests -v
```

## Structure
`app.py` (routes) · `db.py` (schéma, migrations, paramètres) · `fiscal.py` (calculs) ·
`documents.py` (PDF) · `wsgi.py` (gunicorn) · `templates/` · `static/` · `tests/` ·
`Dockerfile` · `docker-compose.yml`
