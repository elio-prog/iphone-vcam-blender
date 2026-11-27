# iPhone VCam pour Blender

*[English](README.md)*

Utiliser un iPhone comme caméra virtuelle dans Blender : l'iPhone envoie sa position
(ARKit), une caméra Blender la suit, et Blender renvoie l'image sur l'écran du téléphone.

> État : **MVP + v1 complète** — tracking ARKit, retour vidéo, prises, contrôles de tournage,
> connexion **par câble** (sans Wi‑Fi, sans saccades), vidéo **H.264** (~10× plus légère),
> connexion Wi‑Fi **sans taper d'IP** (Bonjour / QR) et poses **binaires** (48 octets).
> Fonctionne sur **macOS** (Apple Silicon) et **Windows 10/11** (x64, pas encore testé sur un vrai PC).

> **Projet « vibe codé ».** Il a été construit en discutant avec un assistant de code IA
> ([Claude Code](https://claude.com/claude-code)) : un artiste a décrit le résultat voulu et a testé
> chaque étape sur un vrai iPhone et dans Blender ; l'assistant a écrit le code, les tests et la doc.
> Environ 350 tests automatiques le couvrent et il a servi en vrai sur Mac, mais lis le code avant
> de lui confier quelque chose d'important, et attends-toi à des angles vifs, surtout sous Windows.

## Windows

- **Add-on** : prendre `iphone_vcam-<version>-windows_x64.zip` dans les **Releases**.
- **Vidéo H.264** : encodeur de la carte graphique (NVIDIA, AMD ou Intel), sinon le processeur
  (x264). Le panneau indique lequel, par ex. `H264 (NVIDIA)`.
- **Câble USB** : installer l'app **Appareils Apple** (Microsoft Store) ou **iTunes**.
- **Bonjour** : intégré à Windows 10 (1809+) ; sinon scanner le QR code.
- **Pare-feu** : au premier **Start**, Windows demande d'autoriser Blender : cocher **Réseaux privés**.
- **App iPhone sans Mac** : prendre `VCam-<version>-unsigned.ipa` dans les **Releases** et
  l'installer avec [Sideloadly](https://sideloadly.io) et un Apple ID gratuit (à refaire tous les
  7 jours). Activer ensuite le **Mode développeur** sur l'iPhone et faire confiance au profil dans
  **Réglages › Général › VPN et gestion de l'appareil**.

## Contenu

| Dossier | Rôle |
|---|---|
| `docs/PROTOCOL.md` | format des messages iPhone ↔ Blender (référence) |
| `docs/COORDINATES.md` | conventions d'axes ARKit → Blender, recentrage, échelle |
| `blender_addon/iphone_vcam/` | l'extension Blender (4.2+) |
| `ios/` | app iPhone : `VCam/` (écrans, ARKit), `VCamCore/` (protocole et réseau, testable sur Mac), `project.yml` (XcodeGen) |
| `tools/fake_iphone.py` | simule un iPhone pour tester sans téléphone |
| `tests/` | tests automatiques (+ `tests/golden/` partagé avec l'app iOS) |

## Installer l'add-on dans Blender

1. Télécharger le zip de ton système depuis la page **Releases** du dépôt GitHub
   (`…-macos_arm64.zip` ou `…-windows_x64.zip`), ou les construire :

   ```bash
   "/Applications/Blender.app/Contents/MacOS/Blender" --command extension build --split-platforms --source-dir blender_addon/iphone_vcam --output-dir dist
   ```

2. Dans Blender : **Edit › Preferences › Get Extensions**, menu **⌄** en haut à droite,
   **Install from Disk…**, choisir le zip.
3. Dans la vue 3D, touche **N** → onglet **iPhone VCam** → **Start**.
4. La première fois, macOS demande d'autoriser Blender à **accepter les connexions
   entrantes** (et parfois l'accès au **réseau local**) : réponds **Autoriser**.

Les ports (9100 contrôle, 9101 pose, 9102 vidéo) se changent dans les préférences de l'add-on.

## Utilisation

- La caméra pilotée est celle choisie dans le panneau, sinon la caméra active de la scène.
- Au premier contact, l'add-on crée un empty **`VCam_Origin`** à l'endroit de la caméra
  et y range la caméra. **Déplace / tourne / scale `VCam_Origin`** pour placer ton « plateau ».
  (Une caméra déjà enfant d'un autre objet n'est pas déplacée dans la hiérarchie.)
- **Recentrer** : ta position actuelle dans la pièce devient la position actuelle de la
  caméra, sans saut. L'horizon (tangage / roulis) reste réel.
- **Échelle** : multiplie tes déplacements (0,1 = maquette, 10 = grue). Changer l'échelle
  recentre automatiquement pour éviter un saut.
- **Lissage** : 0 = brut, 0,15 = « épaule » léger, 0,5+ = très doux. N'affecte que l'aperçu.
- **Anti-saccades (ms)** : le Wi‑Fi livre les positions de l'iPhone par paquets, ce qui fait
  avancer la caméra par à-coups. Avec 40 ms (défaut), l'aperçu est rejoué 40 ms en retard
  et interpolé : mouvement fluide, contre 40 ms de latence en plus. 0 = réactivité maximale.
  Si le panneau indique des poses « late » souvent (plus de 5 %), monte à 60–80 ms.
  Les prises enregistrées ne sont pas concernées : elles utilisent l'heure de capture ARKit.
- **Sauts d'ARKit** : si le suivi de l'iPhone « diverge » (saut impossible de plusieurs
  mètres), la caméra se fige puis repart sans saut dès qu'ARKit est stable ; une prise en
  cours est arrêtée et gardée.
- **Diagnostic (10 s)** dans le panneau : dit si des saccades viennent du Wi‑Fi ou de Blender.
- Si le tracking devient « limited » ou si le téléphone se déconnecte, la caméra se fige
  et attend. Une reconnexion de la même session reprend là où elle en était.

## Installer l'app sur l'iPhone (pas à pas)

À faire une fois :

1. **Xcode › Settings… › Components** : installer la plateforme **iOS 26.5**
   (plusieurs Go). Sans elle, Xcode ne peut pas compiler pour un iPhone.
2. **Xcode › Settings… › Accounts** : bouton **+** › **Apple ID** › te connecter.
   Une « Personal Team » gratuite apparaît.
3. Sur l'iPhone : **Réglages › Confidentialité et sécurité › Mode développeur** → activer
   (l'iPhone redémarre). L'option n'apparaît qu'après avoir branché l'iPhone au Mac
   avec Xcode ouvert.
4. Générer et ouvrir le projet :

   ```bash
   cd ios && xcodegen generate && open VCam.xcodeproj
   ```

5. Dans Xcode, cliquer sur le projet **VCam** (à gauche) › cible **VCam** › onglet
   **Signing & Capabilities** › **Team** : choisir ta Personal Team.
   Pour que ce choix survive à `xcodegen generate`, crée `ios/Config/Local.xcconfig`
   (non versionné) avec `DEVELOPMENT_TEAM = <ton Team ID>` et un identifiant à toi :
   `PRODUCT_BUNDLE_IDENTIFIER = com.tonnom.iphonevcam`.
6. Brancher l'iPhone en USB, accepter « Faire confiance à cet ordinateur », le choisir en
   haut de la fenêtre Xcode, puis **Cmd+R**.
7. Premier lancement : l'iPhone refuse l'app « développeur non approuvé » →
   **Réglages › Général › VPN et gestion de l'appareil** › ton Apple ID › **Faire confiance**.
   Relancer l'app, accepter **Caméra** et **Réseau local**.

Avec un compte gratuit, l'app **expire au bout de 7 jours** : rebrancher l'iPhone et
refaire **Cmd+R** dans Xcode chaque semaine (3 apps max installées ainsi par appareil).

## Par câble USB (recommandé)

Branche l'iPhone au Mac avec un câble, ouvre l'app VCam, clique **Start** dans Blender :
c'est tout. Pas d'adresse IP à saisir, ça marche **Wi‑Fi coupé**, et les poses arrivent
parfaitement régulières (gigue ~3 ms contre ~35 ms en Wi‑Fi), donc l'anti-saccades se
coupe tout seul et la latence baisse. Le panneau affiche « USB: connected by cable » et
le HUD de l'iPhone « Blender · USB ». Débrancher le câble → l'app repasse en Wi‑Fi si une
adresse est configurée. (Préférences de l'add-on : case **USB cable**, activée par défaut.)

## Utiliser l'app

1. Blender : onglet **iPhone VCam** › **Start**.
2. iPhone : ouvrir VCam. Il se connecte **tout seul** :
   - **par câble** si l'iPhone est branché au Mac ;
   - sinon **en Wi‑Fi** : Blender s'annonce sur le réseau (Bonjour) et l'app le trouve.
     S'il y a plusieurs Mac avec Blender, choisis le tien dans l'écran de connexion
     (roue crantée) ; l'app s'en souviendra.
   - Si le réseau bloque Bonjour (Wi‑Fi d'entreprise, partage de connexion…) : dans
     Blender, sous-panneau **Connect over Wi‑Fi**, scanne le **QR code** avec l'appareil
     photo de l'iPhone et touche « Ouvrir dans VCam ». Dernier recours : taper l'IP.
   - **Se déconnecter** coupe la connexion automatique jusqu'à la prochaine connexion manuelle.
3. **Tenir le téléphone en paysage, bord du bas (port de charge) à DROITE**, caméra arrière
   vers la scène. L'interface n'est à l'endroit que dans ce sens.
4. Bouger un peu pour que le badge passe à **Tracking OK**, puis **Recentrer**.

Le badge Blender passe au rouge en moins de 2 s si le Wi‑Fi coupe, et l'app se
reconnecte toute seule ; côté Blender, la caméra se fige au bout de 3 s sans nouvelles.

## Les contrôles sur l'iPhone

| Où | Quoi |
|---|---|
| Gauche | **Focale** 18–200 mm (curseur vertical). Ou **pincer** le viseur pour zoomer. |
| Droite | Connexion ⚙︎, **réglages** (échelle, lissage, caméra), **REC** (3‑2‑1), **Recentrer** |
| Bas | **Lecture / pause** et **curseur de la timeline** (scrub), frame courante |
| Haut | État Blender et tracking, **chrono REC** + nom de la prise, **choix de caméra** |
| Centre | **Horizon artificiel** (vert quand le téléphone est à plat), alerte si le tracking se dégrade |

Tout est bidirectionnel : une focale ou une frame changée dans Blender s'affiche sur
l'iPhone, et inversement (mesuré : ~3 ms entre la commande et l'état renvoyé, en local).
Pendant une prise, recentrage, échelle, lecture et changement de caméra sont bloqués.

## Le viseur (retour vidéo)

L'écran de l'iPhone montre **la vue de la caméra Blender**, rendue en temps réel
(960×540, 30 i/s). Le HUD affiche les images/s reçues et la **latence** (du mouvement
du téléphone à l'image, en ms).

- L'image suit l'ombrage du **plus grand viewport 3D** ouvert (Solid, Material
  Preview…). Astuce : garde un viewport dédié réglé comme tu veux voir la scène sur
  l'iPhone. Si aucun viewport 3D n'est ouvert, pas d'image.
- Les overlays (grille, icônes de lampes…) sont masqués dans la vidéo ; case
  **Video Overlays** pour les garder.
- Si l'image paraît terne ou trop claire, décoche **Video Color Management**.
- Le panneau affiche le codec, le débit (Mbit/s) et les temps : rendu, encodage, envoi.
- **H.264 ou JPEG** : réglage **Vidéo** dans le tiroir des réglages de l'app (bouton
  curseurs). H.264 (par défaut) est environ 10 fois plus léger, ce qui aide surtout en
  Wi‑Fi ; JPEG reste là pour comparer, ou en secours. Le HUD indique ce que Blender
  envoie vraiment (« Vidéo 30 i/s · H.264 »). H.264 demande **Blender 5.1+** ; avec un
  Blender plus ancien, l'add-on envoie du JPEG automatiquement.
- `view_stream.py` (ci-dessous) ne lit que le JPEG : s'il reste figé pendant
  que l'iPhone est en H.264 par câble, passe l'app en JPEG le temps du debug.

Voir le flux sur le Mac, sans iPhone : après **Start** dans Blender,

```bash
.venv/bin/python tools/view_stream.py --host 127.0.0.1
```

puis ouvrir http://localhost:8090 dans un navigateur.

## Enregistrer des prises

1. Cadre en live, puis **REC** sur l'iPhone : compte à rebours 3‑2‑1, Blender revient au
   **frame de début** de la scène et lance la lecture, pour que tu tournes en même temps
   que l'animation de la scène.
2. **REC** à nouveau pour arrêter. La prise devient une Action **`VCam_Take_001`**,
   `VCam_Take_002`… : une clé par image (position, rotation, focale), à la cadence de la scène.
   Elle est gardée dans le fichier même si elle n'est assignée à rien.
3. La caméra **reste en live** après la prise. Dans le panneau, sous-panneau **Takes** :
   - ▶ **Revoir** : met la prise sur la caméra (le live se met en pause pour cette caméra) ;
   - ⟳ **Re-baker** : recalcule la prise depuis les données brutes avec un autre
     **lissage** ou une autre **échelle** (rien n'est perdu) ;
   - bouton **Live** : retire l'animation de la caméra, l'iPhone la reprend.
     Appuyer sur REC fait la même chose automatiquement.

Pendant une prise, le recentrage, l'échelle et le changement de caméra sont bloqués
(sinon la prise serait incohérente). Pendant la prise, Blender lit en « Frame Dropping »
pour rester en temps réel, puis remet ton réglage. Si le Wi‑Fi coupe pendant une prise,
ce qui a été capté est quand même enregistré.

## Tester sans iPhone

Dans Blender, cliquer **Start** dans l'onglet iPhone VCam, puis dans un terminal :

```bash
.venv/bin/python tools/fake_iphone.py --host 127.0.0.1 --path dolly --duration 10
```

La caméra avance de 1 m (× échelle) en 10 s. Ajouter `--record` pour enregistrer une prise
(0,5 s de tracking, puis REC pendant la durée demandée). Autres trajectoires : `static`, `orbit`,
`crane`, `handheld`. Le panneau affiche l'appareil connecté, les poses/s et le temps du tick.

## Lancer les tests (Mac)

Tout d'un coup (Python, Swift, Blender) :

```bash
tests/run_all.sh
```

Ou séparément :

Une seule fois, créer l'environnement Python du projet :

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
```

Tests purs Python :

```bash
.venv/bin/python -m pytest -q
```

Tests dans Blender sans interface (maths vs `mathutils`, add-on complet avec le simulateur) :

```bash
"/Applications/Blender.app/Contents/MacOS/Blender" --background --factory-startup --python tests/blender/test_addon_headless.py
```

## Licences

Add-on Blender : GPL-3.0-or-later. App iOS : MIT. Voir `LICENSE` et `THIRD_PARTY.md`.
