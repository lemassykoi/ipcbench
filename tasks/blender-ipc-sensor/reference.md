# Référence — blender-ipc-sensor

Contrat vérifié mécaniquement par `checks.py` (aucun jugement LLM) :

- `exports/sensor.glb` : magic `glTF`, version 2, JSON chunk parseable.
- Nœuds GLB : `SensorBody`, `MountBracket`, `StatusLED`, chacun porteur de
  géométrie (`mesh` avec un `POSITION`, directement ou via un nœud enfant).
- Matériau lié aux primitives de `SensorBody` : `pbrMetallicRoughness` avec
  `metallicFactor` ~0,2 (±0,15) et `roughnessFactor` ~0,4 (±0,15). Un matériau
  présent mais non référencé par `SensorBody` ne compte pas.
- Matériau lié aux primitives de `StatusLED` : `emissiveFactor` avec au moins
  une composante > 0 (même exigence de liaison).
- Dimensions de `SensorBody` : boîte englobante calculée depuis les accesseurs
  `POSITION` `min`/`max` (absents → échec) et les transformations du/des nœuds
  (échelle/matrice), en tenant compte de la conversion Blender Z-up → glTF Y-up :
  les trois dimensions triées doivent être dans ±30 % de 0,04 / 0,06 / 0,12 m.
- `session.blend` présent, > 10 Ko, et en-tête Blender réel : `BLENDER`,
  gzip (`\x1f\x8b`) ou zstd (`\x28\xb5\x2f\xfd`). Un fichier texte > 10 Ko échoue.
- Au moins 5 appels à des outils Blender dans la trace (dont au moins un
  `execute_blender_code`), et au moins une capture dans `_shots/`.
- `FINAL.md` mentionne le `.glb` et le `.blend`.

Le script doit être conduit dans la session live (les outils Blender sont
nécessaires) et auto-vérifié. Aucun fichier hors workspace n'est modifié.
