"""codex — documentation automatique du traitement des logs par les TA (Technology Add-ons) Splunk.

Le package lit les fichiers .conf des TA, calcule la configuration effective (comme btool) puis produit,
pour chaque technologie, une documentation exportable en Word (.docx), HTML autonome ou JSON.

Modules :
- conf      : lecture des fichiers .conf / .meta Splunk et calcul de précédence entre couches
              (<app>/default, <app>/local, system/…), à la manière de btool ;
- parsers   : analyse syntaxique des valeurs de directives (regex, FORMAT, alias, lookups, eval),
              fonctions pures sans état ;
- knowledge : référentiels (classification des directives props.conf, valeurs par défaut Splunk,
              mots-clés de regroupement par technologie, table CIM de secours) ;
- sources   : sources externes aux TA (lookup des relais syslog, inputs des heavy forwarders) ;
- analyze   : analyse du traitement des logs (technologies, chaînes d'indexation, champs, CIM, alertes) ;
- diagram   : schémas du cheminement des logs (modèle de dessin, rendus SVG pur Python et PNG via Pillow) ;
- document  : modèle de document d'une technologie, indépendant du format de sortie (liste de blocs) ;
- docx      : écriture d'un .docx Office Open XML avec la seule bibliothèque standard ;
- export    : exports .docx, HTML et JSON, rendu des figures PNG/SVG, utilitaires (noms, images).
"""
