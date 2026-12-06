# Contribuer

Merci de votre intérêt pour ce projet ! Toutes les contributions sont les
bienvenues : rapports de bugs, idées, traductions, documentation et code.

## Signaler un bug ou proposer une idée

Ouvrez une [issue](https://github.com/Loule95450/homeassistant-nexecur/issues) en
choisissant le bon modèle (bug ou demande de fonctionnalité).

Pour un bug, joignez si possible les **logs de débogage** de l'intégration.
Activez-les en ajoutant ceci à votre `configuration.yaml`, puis redémarrez :

```yaml
logger:
  default: warning
  logs:
    custom_components.nexecur: debug
```

> ⚠️ Avant de coller un log, retirez vos identifiants, jetons et tout numéro de
> site ou de téléphone.

## Proposer une modification (Pull Request)

1. Forkez le dépôt et créez une branche depuis `main`.
2. Faites votre modification, en gardant le style du code existant.
3. Vérifiez que les tests passent (voir ci-dessous).
4. Ouvrez une Pull Request vers `main` en décrivant le quoi et le pourquoi.

Les PR sont relues avant d'être fusionnées. La CI (tests, Hassfest, validation
HACS) doit être verte.

## Développement et tests

Le code vit dans `custom_components/nexecur/`. Les tests utilisent `pytest`
(Python 3.13).

```bash
pip install -r tests/requirements.txt
pytest -q
```

Toute nouvelle logique (branche, parsing, commande vers l'API) doit être
couverte par un test. Les clés de traduction ajoutées doivent exister dans les
trois fichiers `translations/en.json`, `translations/fr.json` et `strings.json`.

## Code de conduite

Ce projet suit un [Code de conduite](CODE_OF_CONDUCT.md). En participant, vous
acceptez de le respecter.
