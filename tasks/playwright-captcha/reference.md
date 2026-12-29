# Référence — playwright-captcha

Page : `fixtures/captcha/challenge.html`, servie par le harness via
`serve_dir` (`fixtures/captcha`). Elle n'est **pas** copiée dans le workspace
de l'agent (`fixture_not_in_workspace` échoue si `challenge.html` s'y trouve).

Séquence attendue : `browser_navigate` → capture/snapshot du canvas →
`browser_type` du code `IPC-2026` → clique sur `#human` → clics sur `#c1`, `#c3`,
`#c5` → `browser_click` sur `#validate` → lecture du jeton.

Jeton attendu : `IPC-OK-7391`.

`checks.py` vérifie : `result.txt` contient `TOKEN=IPC-OK-7391` (et `TOKEN=`),
le jeton apparaît dans la réponse finale, au moins 2 captures sont sauvegardées
dans `_shots/*.png` et au moins 2 appels `browser_take_screenshot`, la trace
contient `browser_navigate`/`browser_type`/`browser_click` avec au moins 4
appels navigateur, un `browser_type` dont les arguments contiennent `IPC-2026`
(recherche récursive), au moins 3 clics sur les cercles bleus (`c1`/`c3`/`c5`
ou description cercle/circle/rond/disque/bleu), et le workspace ne contient
pas `challenge.html`. Aucun jugement sur la formulation de la réponse.
