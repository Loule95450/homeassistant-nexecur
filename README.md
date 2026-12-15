<p align="center">
  <img src="https://brands.home-assistant.io/nexecur/logo.png" alt="Nexecur" height="80">
</p>

# Nexecur - Home Assistant Integration (HACS)

**Français** · [English](README.en.md)

![GitHub release](https://img.shields.io/github/release/Loule95450/homeassistant-nexecur.svg)
![Téléchargements](https://img.shields.io/github/downloads/Loule95450/homeassistant-nexecur/total.svg?label=t%C3%A9l%C3%A9chargements)
![Installations](https://img.shields.io/badge/dynamic/json?label=installations&query=%24.nexecur.total&url=https%3A%2F%2Fanalytics.home-assistant.io%2Fcustom_integrations.json)
![GitHub repo size](https://img.shields.io/github/repo-size/Loule95450/homeassistant-nexecur.svg)
![GitHub License](https://img.shields.io/github/license/Loule95450/homeassistant-nexecur.svg)
[![Tests](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/tests.yml/badge.svg)](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/tests.yml)
[![Hassfest](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/hassfest.yml/badge.svg)](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/hassfest.yml)
[![Validate](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/validate.yml/badge.svg)](https://github.com/Loule95450/homeassistant-nexecur/actions/workflows/validate.yml)

[![Ajouter à HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Loule95450&repository=homeassistant-nexecur&category=integration)
[![Ajouter l'intégration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=nexecur)

Pilotez votre alarme **Nexecur** depuis Home Assistant : armez, désarmez, suivez l'état en temps réel et déclenchez vos automatisations. L'intégration fonctionne avec les trois applications Nexecur :

- **Mon Nexecur** (alarmes Videofied)
- **Nexecur Protection** (alarmes Hikvision AX PRO)
- **Ma Protection Maison** (offre Crédit Agricole / Nexecur)

Vous vous connectez avec les mêmes identifiants que votre application mobile. Rien d'autre à installer.

---

## Ce que vous pouvez faire

### Votre alarme dans Home Assistant
- Armer (absence totale), armer en mode nuit ou partiel, et désarmer
- Voir l'état en direct : désarmé, armé, armement en cours, **intrusion en cours**, ou centrale déconnectée
- Déclencher des automatisations sur chaque changement d'état (notification, lumières, etc.)
- L'état se rafraîchit automatiquement toutes les 30 secondes

### Selon votre application
- **Mon Nexecur** : vos caméras, avec le flux vidéo à la demande
- **Ma Protection Maison** : la température du site, l'état de vos détecteurs, sirènes et lecteurs de badge (connecté, pile faible, inhibé, signal), et vos caméras
- **Nexecur Protection** : le panneau d'alarme (armer / désarmer / état)

---

## Installation

### Via HACS (recommandé)

**En un clic**, si Home Assistant est ouvert dans ce navigateur :

[![Ajouter à HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Loule95450&repository=homeassistant-nexecur&category=integration)

Ce bouton ouvre le dépôt dans HACS sur **votre** instance. Cliquez ensuite sur
**Télécharger**, redémarrez Home Assistant, puis ajoutez l'intégration :

[![Ajouter l'intégration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=nexecur)

<details>
<summary>À la main, si les boutons ne fonctionnent pas</summary>

1. Dans HACS, ajoutez ce dépôt comme **Custom Repository** :
   - URL : `https://github.com/Loule95450/homeassistant-nexecur`
   - Catégorie : `Integration`
2. Installez l'intégration **Nexecur**
3. Redémarrez Home Assistant
4. Allez dans **Paramètres > Appareils et services > Ajouter une intégration**
5. Recherchez **Nexecur**

</details>

> ⚠️ **Une seule intégration Nexecur à la fois.** Si une autre intégration
> Nexecur est déjà installée, désinstallez-la et supprimez le dossier
> `config/custom_components/nexecur` avant d'installer celle-ci. Sinon, les
> fichiers se mélangent et la connexion échoue.

---

## Configuration

### Étape 1 : choisissez votre application

À l'ajout de l'intégration, sélectionnez l'application que vous utilisez sur votre téléphone :

| Application | Identifiants à saisir |
|-------------|-----------------------|
| **Mon Nexecur** | ID site + PIN de l'application Mon Nexecur |
| **Nexecur Protection** | Téléphone ou email + mot de passe du compte Cloud |
| **Ma Protection Maison** | Email + mot de passe de l'application Ma Protection Maison |

> **Les trois applications ne partagent aucun compte.** Ce sont trois services
> différents. Des identifiants valides sur l'une sont *inconnus* sur les autres :
> si la connexion échoue avec « Ce compte est inconnu », vous avez choisi la
> mauvaise application.

### Étape 2 : vos identifiants

Saisissez les mêmes identifiants que dans votre application mobile. Le champ
**Nom de l'appareil** est optionnel (par défaut « Home Assistant »).

- **Nexecur Protection** vous demande aussi votre méthode de connexion (téléphone
  ou email) et le **nom de votre réseau WiFi (SSID)**, celui sur lequel la
  centrale est connectée.
- **Ma Protection Maison** se connecte avec l'email et le mot de passe seuls :
  laissez le champ **Secret client** vide. Si votre téléphone n'est pas encore
  reconnu par le compte, un **SMS d'autorisation** vous est envoyé ; suivez-le,
  puis validez l'étape. Si votre compte gère plusieurs sites, on vous demande
  lequel contrôler (ajoutez l'intégration une fois par site).

### Codes d'alarme (optionnels)

Vous pouvez exiger un code pour armer ou désarmer depuis Home Assistant, dans
les options de l'intégration. Le code de désarmement, une fois défini, ne peut
plus être modifié sans supprimer l'intégration ; le code d'armement se change à
tout moment (laissez vide pour le retirer).

---

## Exemples d'automatisations

### Armer l'alarme au départ

```yaml
automation:
  - alias: "Armer alarme au départ"
    trigger:
      - platform: state
        entity_id: group.famille
        to: "not_home"
    action:
      - service: alarm_control_panel.alarm_arm_away
        target:
          entity_id: alarm_control_panel.nexecur_alarm
```

### Désarmer à l'arrivée

```yaml
automation:
  - alias: "Désarmer alarme à l'arrivée"
    trigger:
      - platform: state
        entity_id: person.moi
        to: "home"
    action:
      - service: alarm_control_panel.alarm_disarm
        target:
          entity_id: alarm_control_panel.nexecur_alarm
```

### Notification sur changement d'état

```yaml
automation:
  - alias: "Notification état alarme"
    trigger:
      - platform: state
        entity_id: alarm_control_panel.nexecur_alarm
    action:
      - service: notify.mobile_app
        data:
          title: "Alarme Nexecur"
          message: "État: {{ states('alarm_control_panel.nexecur_alarm') }}"
```

---

## Dépannage

### « Échec de l'authentification »

- Utilisez exactement les mêmes identifiants que votre application mobile.
- **Mon Nexecur** : ID site + PIN. **Nexecur Protection** : numéro/email + mot de
  passe du compte Cloud (pas le PIN de l'alarme). **Ma Protection Maison** :
  email + mot de passe de l'application.
- Vérifiez surtout que vous avez choisi la **bonne application** à l'étape 1.

### « Ce compte est inconnu du cloud Hikvision »

Ce n'est pas un problème de mot de passe : le compte n'existe pas sur ce service.
Dans la quasi-totalité des cas, c'est la **mauvaise application** qui a été
choisie. Si vous utilisez **Mon Nexecur**, revenez à l'étape 1 et sélectionnez-la.

### L'alarme s'arme mais affiche « désarmé »

Mettez l'intégration à jour. Depuis la version 5.0.0, tous les états de la
centrale sont reconnus et un état inconnu n'est plus affiché comme « désarmé ».

### « Absent » arme un mode partiel au lieu du mode total

Votre centrale est câblée à l'envers de la configuration par défaut. Activez
l'option **« Inverser le statut »** dans **Paramètres > Appareils et services >
Nexecur > Configurer**. L'intégration se recharge toute seule.

### Les caméras ne s'affichent pas

Les caméras existent pour **Mon Nexecur** et **Ma Protection Maison**, pas pour
**Nexecur Protection**. Sur Mon Nexecur, activez le flux correspondant pour le
voir ; il s'éteint après 30 secondes (limitation de l'API Nexecur).

### L'état ne se met pas à jour tout de suite

L'intégration interroge Nexecur toutes les 30 secondes. Attendez le prochain
cycle, ou rechargez l'intégration.

---

## Nouveautés

Le détail de chaque version est sur la page
[Releases](https://github.com/Loule95450/homeassistant-nexecur/releases).

- **5.2.0** — Les trois applications : gestion des erreurs plus fiable. Après un
  changement de mot de passe ou de code, l'intégration **cesse de réessayer** et
  propose de se reconnecter, au lieu de boucler et risquer de bloquer le compte.
  Pendant une panne du service, l'alarme passe **« indisponible »** au lieu
  d'afficher un état figé ou « désarmé » par erreur. Corrections demandées pour
  l'entrée au catalogue HACS.
- **5.1.8** — Ma Protection Maison : l'intégration se présente désormais au
  service exactement comme l'application Android (même identifiant d'appareil et
  mêmes requêtes), pour que le compte continue de la reconnaître. Nouvelle
  tentative pour supprimer la déconnexion de nuit (vers 4 h). La mise à jour
  demande **une dernière autorisation par SMS** (l'identifiant d'appareil
  change), puis plus rien à refaire.
- **5.1.7** — Ma Protection Maison : l'intégration s'enregistre désormais
  auprès du service comme le fait l'application mobile, pour que l'appareil
  conserve son autorisation. Objectif : supprimer la déconnexion de nuit (vers
  4 h) qui faisait passer l'alarme « indisponible » et obligeait à refaire une
  autorisation par SMS, voire à supprimer puis réajouter l'intégration.
- **5.1.6** — Ma Protection Maison : si l'état reste « indisponible » plusieurs
  minutes, l'intégration repart d'une connexion neuve et revérifie
  l'autorisation ; si celle-ci est perdue, elle propose la ré-authentification
  par SMS au lieu de rester bloquée en nouvelle tentative, sans supprimer puis
  réajouter l'intégration.
- **5.1.5** — Ma Protection Maison : une liste de sites vide n'est plus
  traitée comme un site supprimé — l'intégration réessaie, puis propose la
  ré-authentification par SMS si l'appareil a perdu son autorisation.
- **5.1.4** — Ma Protection Maison : correction de l'adresse du serveur. Les
  appels partaient vers le mauvais hôte, ce qui empêchait l'envoi du SMS
  d'autorisation et bloquait la connexion sur « service indisponible ».
- **5.1.3** — Ma Protection Maison : ajout de l'en-tête de marque attendu par le
  serveur, qui corrige le « service indisponible » juste après la connexion.
- **5.1.2** — Ma Protection Maison : connexion corrigée, autorisation par SMS
  (2FA), et commandes d'armement / désarmement fiabilisées.
- **5.1.0** — Prise en charge de **Ma Protection Maison** (3ᵉ application).
- **5.0.0** — Les états de la centrale sont enfin tous reconnus : une intrusion
  remonte bien en « intrusion en cours » au lieu de « désarmé ».

---

## Licence

Ce projet est distribué sous licence **GNU Affero General Public License v3.0**
(voir [LICENSE](LICENSE)).

```
Copyright (C) 2025 Loule95450

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU Affero General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version.

This program is distributed in the hope that it will be useful, but WITHOUT ANY
WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
PARTICULAR PURPOSE. See the GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License along
with this program. If not, see <https://www.gnu.org/licenses/>.
```

---

## Avertissement légal

Ce code n'est en aucun cas affilié, autorisé, maintenu, sponsorisé ou approuvé par Nexecur ou l'une de ses filiales. Il s'agit d'une API indépendante et non-officielle. **Utilisez à vos propres risques.**
