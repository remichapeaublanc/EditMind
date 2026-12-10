# Scripts de peuplement (`seeds`)

Les scripts de peuplement nominatifs (participants, équipe de tournage et correspondances opérateurs) ont été **retirés avant publication** pour protéger les données personnelles des personnes filmées et de l'équipe.

Pour initialiser votre propre base de test, créez des scripts locaux (non versionnés) qui insèrent dans la table `public.persons` (`name`, `role`, `description`, `bib_number`) et `public.claims` (`claim_type = 'camera_operator'`) via `editmind_client.get_db()` — par exemple avec des entrées fictives (`Alice MARTIN`, `Bob DUPONT`).
