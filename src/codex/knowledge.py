"""Référentiels : classification des directives props.conf, valeurs par défaut Splunk,
mots-clés de regroupement par technologie et table CIM de secours (utilisée si
Splunk_SA_CIM n'est pas présent dans les apps lues).

Ce module ne contient que des données et des fonctions de consultation, sans état.
"""
import json  # lecture des data models CIM (fichiers data/models/*.json)
import os    # parcours des dossiers d'apps
import re    # motifs de reconnaissance (technologies, libellés, tags)

from .i18n import _  # traduction des textes affichés (français / anglais)

# --- Directives props.conf ---------------------------------------------------------------
# Directives appliquées à l'indexation (pipelines parsing/typing des HF ou des indexeurs), nom exact.
INDEX_TIME_EXACT = set("""
LINE_BREAKER LINE_BREAKER_LOOKBEHIND SHOULD_LINEMERGE BREAK_ONLY_BEFORE BREAK_ONLY_BEFORE_DATE
MUST_BREAK_AFTER MUST_NOT_BREAK_AFTER MUST_NOT_BREAK_BEFORE MAX_EVENTS TRUNCATE
TIME_PREFIX TIME_FORMAT MAX_TIMESTAMP_LOOKAHEAD TZ TZ_ALIAS DATETIME_CONFIG MAX_DAYS_AGO
MAX_DAYS_HENCE MAX_DIFF_SECS_AGO MAX_DIFF_SECS_HENCE ADD_EXTRA_TIME_FIELDS
DETERMINE_TIMESTAMP_DATE_WITH_SYSTEM_TIME CHARSET NO_BINARY_CHECK EVENT_BREAKER_ENABLE
EVENT_BREAKER LB_CHUNK_BREAKER INDEXED_EXTRACTIONS FIELD_DELIMITER FIELD_QUOTE FIELD_HEADER_REGEX
HEADER_FIELD_DELIMITER HEADER_FIELD_QUOTE HEADER_FIELD_LINE_NUMBER HEADER_FIELD_ACCEPTABLE_SPECIAL_CHARACTERS
FIELD_NAMES TIMESTAMP_FIELDS PREAMBLE_REGEX MISSING_VALUE_REGEX JSON_TRIM_BRACES_IN_ARRAY_NAMES
HEADER_MODE CHECK_FOR_HEADER ANNOTATE_PUNCT SEGMENTATION LEARN_SOURCETYPE LEARN_MODEL
priority sourcetype CHECK_METHOD initCrcLength METRICS_PROTOCOL STATSD-DIM-TRANSFORMS
SHOULD_LINEMERGE MAX_EVENTS DEPTH_LIMIT MATCH_LIMIT unarchive_cmd unarchive_sourcetype
""".split())
# Directives d'indexation « à classe » : PREFIXE-<nom de classe>.
INDEX_TIME_PREFIX = ("SEDCMD-", "TRANSFORMS-", "RULESET-", "RULESET_DESC-", "SEGMENTATION-",
                     "METRIC-", "STATSD-", "BREAK_ONLY_BEFORE")
# Directives appliquées à la recherche (search heads), nom exact puis préfixes de classe.
SEARCH_TIME_EXACT = set("KV_MODE KV_TRIM_SPACES AUTO_KV_JSON rename".split())
SEARCH_TIME_PREFIX = ("EXTRACT-", "REPORT-", "FIELDALIAS-", "EVAL-", "LOOKUP-")
# Clés d'affichage dans l'interface (assistant d'ajout de données), sans effet sur le traitement.
UI_KEYS = set("category description pulldown_type disabled".split())

# Préfixes de classes reconnus par Splunk.
CLASS_PREFIXES = ("EXTRACT", "REPORT", "FIELDALIAS", "EVAL", "LOOKUP", "TRANSFORMS", "SEDCMD", "RULESET")
# Clé mal formée : préfixe suivi de « _ » au lieu de « - » (ex. EXTRACT_fqdn) -> ignorée par Splunk.
MALFORMED_CLASS_RE = re.compile(r"^(EXTRACT|REPORT|FIELDALIAS|EVAL|LOOKUP|TRANSFORMS|SEDCMD|RULESET)(_|$)(.*)$")

# Phase « parsing » (découpage en événements, horodatage, extractions structurées) :
# ignorée pour les flux HEC /event, qui arrivent déjà découpés et horodatés.
PARSING_KEYS = set("""LINE_BREAKER LINE_BREAKER_LOOKBEHIND SHOULD_LINEMERGE BREAK_ONLY_BEFORE
BREAK_ONLY_BEFORE_DATE MUST_BREAK_AFTER MUST_NOT_BREAK_AFTER MUST_NOT_BREAK_BEFORE MAX_EVENTS TRUNCATE
TIME_PREFIX TIME_FORMAT MAX_TIMESTAMP_LOOKAHEAD TZ TZ_ALIAS DATETIME_CONFIG MAX_DAYS_AGO MAX_DAYS_HENCE
MAX_DIFF_SECS_AGO MAX_DIFF_SECS_HENCE CHARSET EVENT_BREAKER_ENABLE EVENT_BREAKER LB_CHUNK_BREAKER
INDEXED_EXTRACTIONS FIELD_DELIMITER FIELD_QUOTE HEADER_FIELD_DELIMITER FIELD_NAMES TIMESTAMP_FIELDS
PREAMBLE_REGEX HEADER_MODE CHECK_FOR_HEADER NO_BINARY_CHECK""".split())

# Valeurs par défaut de Splunk (system/default/props.conf [default]) affichées quand une directive
# n'est définie nulle part, pour que le lecteur connaisse le comportement réel.
SPLUNK_DEFAULTS = {
    "SHOULD_LINEMERGE": "true",
    "LINE_BREAKER": "([\\r\\n]+)",
    "TRUNCATE": "10000",
    "MAX_TIMESTAMP_LOOKAHEAD": "128",
    "BREAK_ONLY_BEFORE_DATE": "true",
    "MAX_EVENTS": "256",
    "KV_MODE": "auto",
    "TZ": "(fuseau du serveur de parsing)",
    "TIME_PREFIX": "(aucun : recherche dès le début de l'événement)",
    "TIME_FORMAT": "(détection automatique via datetime.xml)",
    "CHARSET": "UTF-8",
    "ANNOTATE_PUNCT": "true",
}
# Ordre d'affichage des directives de parsing dans les documents (les plus structurantes d'abord).
PARSING_SHOWN = ["LINE_BREAKER", "SHOULD_LINEMERGE", "TRUNCATE", "TIME_PREFIX", "TIME_FORMAT",
                 "MAX_TIMESTAMP_LOOKAHEAD", "TZ", "DATETIME_CONFIG", "CHARSET", "EVENT_BREAKER_ENABLE",
                 "EVENT_BREAKER", "INDEXED_EXTRACTIONS", "FIELD_DELIMITER", "FIELD_NAMES", "TIMESTAMP_FIELDS",
                 "HEADER_MODE", "CHECK_FOR_HEADER", "BREAK_ONLY_BEFORE", "MUST_BREAK_AFTER", "MAX_EVENTS",
                 "MAX_DAYS_AGO", "NO_BINARY_CHECK"]


def phase_of(key):
    """Phase d'une directive props.conf : 'search' (recherche), 'index' (indexation),
    'ui' (affichage) ou 'other' (inconnue/autre)."""
    if key in SEARCH_TIME_EXACT or key.startswith(SEARCH_TIME_PREFIX):
        return "search"
    if key in INDEX_TIME_EXACT or key.startswith(INDEX_TIME_PREFIX):
        return "index"
    if key in UI_KEYS:
        return "ui"
    return "other"


# --- Mots-clés de regroupement par technologie ---------------------------------------------
# (clé interne, motif recherché dans le nom d'app / le libellé / le sourcetype, nom par défaut).
# L'ordre compte : la première technologie dont le motif correspond l'emporte.
TECH_KEYWORDS = [
    ("fortinet", r"forti", "Fortinet FortiGate"),
    ("windows", r"windows|wineventlog|winhost|winregistry|winprintmon|winnetmon|dhcpsrvlog|ms:iis|perfmon|wmi:|msad|admon|ms:ad", "Microsoft Windows"),
    ("defender", r"defender|ms365:defender|m365:defender|ms:atp", "Microsoft Defender"),
    ("o365", r"o365|office.?365|ms:o365|ms:aad|azure:aad|entra", "Microsoft Office 365"),
    ("aws", r"(^|[^a-z])aws|amazon", "Amazon Web Services"),
    ("gcp", r"google|gcp", "Google Cloud"),
    ("azure", r"azure|mscs", "Microsoft Azure"),
    ("kubernetes", r"kube|k8s", "Kubernetes"),
    ("apache", r"apache|httpd|access_combined", "Apache"),
    ("openldap", r"ldap", "OpenLDAP"),
    ("stormshield", r"stormshield", "Stormshield"),
    ("juniper", r"juniper|netscreen|junos", "Juniper"),
    ("aruba", r"aruba|clearpass", "Aruba"),
    ("checkpoint", r"checkpoint|check.?point|(^|[^a-z])cp_log", "Check Point"),
    ("cisco", r"cisco", "Cisco"),
    ("linux", r"linux|(^|[^a-z])nix|unix|aix|auditd|syslog|bash_history|vmstat|iostat|ps$|top$|netstat|lsof|interfaces|cpu$|df$|hardware|package|protocol|openports|time$|usersWithLoginPrivs|sshdChecks|update$|uptime|who$|rlog|selinux", "Linux / Unix"),
]
# Motifs précompilés, insensibles à la casse.
TECH_RE = [(k, re.compile(p, re.I), n) for k, p, n in TECH_KEYWORDS]


def tech_from_text(text):
    """Technologie reconnue dans un texte (nom d'app, libellé, sourcetype) : (clé, nom) ou (None, None)."""
    for key, rx, name in TECH_RE:
        if rx.search(text or ""):
            return key, name
    return None, None


# Mots parasites retirés des libellés de TA pour obtenir un nom de technologie lisible
# (« Splunk Add-on for Microsoft Windows » -> « Microsoft Windows »).
LABEL_NOISE = re.compile(
    r"(?i)\b(splunk\s+add-?on\s+for|add-?on\s+for\s+splunk|technology\s+add-?on|add-?on|custom|"
    r"by\s+\w+|for\s+splunk|technical|\bTA\b|\bapp\b)\b")


def clean_label(label):
    """Nettoie un libellé de TA pour en faire un nom de technologie (retire « Add-on », « by … », « TA »…)."""
    s = re.sub(r"[_]+", " ", label or "")
    s = LABEL_NOISE.sub(" ", s)
    s = re.sub(r"[_\-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -_")
    return s or (label or "")


# --- CIM -----------------------------------------------------------------------------------
# Table de secours : (data model, dataset, tags requis, champs principaux).
# Un sourcetype relève d'un dataset si l'un de ses eventtypes porte TOUS les tags requis.
# Une chaîne de champs vide signifie « mêmes champs que le dataset parent du même modèle ».
CIM_FALLBACK = [
    ("Alerts", "Alerts", ["alert"], "app body description dest dest_type id mitre_technique_id severity severity_id signature signature_id src src_type subject type user user_name vendor_account"),
    ("Authentication", "Authentication", ["authentication"], "action app authentication_method authentication_service dest dest_bunit dest_category dest_nt_domain dest_priority duration reason response_time signature signature_id src src_bunit src_category src_nt_domain src_priority src_user src_user_bunit src_user_category src_user_id src_user_priority src_user_role src_user_type tag user user_bunit user_category user_id user_priority user_role user_type user_agent vendor_account"),
    ("Authentication", "Privileged_Authentication", ["authentication", "privileged"], ""),
    ("Certificates", "SSL", ["certificate", "ssl"], "dest dest_port duration response_time src src_port ssl_end_time ssl_engine ssl_hash ssl_is_valid ssl_issuer ssl_issuer_common_name ssl_name ssl_policies ssl_serial ssl_signature_algorithm ssl_start_time ssl_subject ssl_subject_common_name ssl_validity_window ssl_version transport"),
    ("Change", "All_Changes", ["change"], "action change_type command dest dest_bunit dest_category dest_priority dvc image_id object object_attrs object_category object_id object_path result result_id src src_bunit src_category src_priority status tag user user_agent user_name user_type vendor_account vendor_product vendor_region"),
    ("Change", "Account_Management", ["change", "account"], "dest_nt_domain src_nt_domain src_user src_user_name src_user_type"),
    ("Change", "Endpoint_Changes", ["change", "endpoint"], ""),
    ("Change", "Network_Changes", ["change", "network"], "device_type direction"),
    ("Change", "Audit_Changes", ["change", "audit"], ""),
    ("Change", "Instance_Changes", ["change", "instance"], ""),
    ("Data_Access", "Data_Access", ["data", "access"], "action app app_id dest dest_name dest_url dvc email object object_attrs object_category object_id object_path object_size owner owner_email owner_id parent_object parent_object_category parent_object_id src user user_group user_id user_role vendor_account vendor_product"),
    ("DLP", "DLP_Incidents", ["dlp", "incident"], "action app category dest dest_bunit dest_category dest_priority dest_zone dlp_type dvc dvc_bunit dvc_category dvc_priority dvc_zone object object_category object_path severity severity_id signature signature_id src src_bunit src_category src_priority src_user src_user_bunit src_user_category src_user_priority src_zone user user_bunit user_category user_priority vendor_product"),
    ("Email", "All_Email", ["email"], "action delay dest dest_bunit dest_category dest_priority duration file_hash file_name file_size filter_action filter_score internal_message_id message_id message_info orig_dest orig_recipient orig_src process process_id protocol recipient recipient_count recipient_domain recipient_status response_time retries return_addr signature signature_extra signature_id size src src_bunit src_category src_priority src_user src_user_bunit src_user_category src_user_domain src_user_priority status_code subject tag url user user_bunit user_category user_priority vendor_product xdelay xref"),
    ("Endpoint", "Ports", ["listening", "port"], "creation_time dest dest_bunit dest_category dest_port dest_priority dest_requires_av dest_should_timesync dest_should_update process_guid process_id src src_bunit src_category src_port src_priority src_requires_av src_should_timesync src_should_update state transport transport_dest_port user user_bunit user_category user_id user_priority vendor_product"),
    ("Endpoint", "Processes", ["process", "report"], "action cpu_load_percent dest dest_bunit dest_category dest_priority mem_used original_file_name os parent_process parent_process_exec parent_process_guid parent_process_id parent_process_name parent_process_path process process_current_directory process_exec process_guid process_hash process_id process_integrity_level process_name process_path user user_bunit user_category user_id user_priority vendor_product"),
    ("Endpoint", "Services", ["service", "report"], "description dest dest_bunit dest_category dest_priority process_guid process_id service service_dll service_dll_path service_dll_hash service_dll_signature_exists service_dll_signature_verified service_exec service_hash service_id service_name service_path service_signature_exists service_signature_verified start_mode status user user_bunit user_category user_priority vendor_product"),
    ("Endpoint", "Filesystem", ["endpoint", "filesystem"], "action dest file_access_time file_acl file_create_time file_hash file_modify_time file_name file_path file_size process_guid process_id user vendor_product"),
    ("Endpoint", "Registry", ["endpoint", "registry"], "action dest process_guid process_id registry_hive registry_key_name registry_path registry_value_data registry_value_name registry_value_text registry_value_type status user vendor_product"),
    ("Intrusion_Detection", "IDS_Attacks", ["ids", "attack"], "action category dest dest_bunit dest_category dest_port dest_priority dvc dvc_bunit dvc_category dvc_priority file_hash file_name file_path ids_type severity severity_id signature signature_id src src_bunit src_category src_priority tag transport user user_bunit user_category user_priority vendor_product"),
    ("Inventory", "All_Inventory", ["inventory"], "description dest dest_bunit dest_category dest_priority enabled family hypervisor_id serial status tag vendor_product version"),
    ("Malware", "Malware_Attacks", ["malware", "attack"], "action category date dest dest_bunit dest_category dest_nt_domain dest_priority dest_requires_av file_hash file_name file_path sender signature signature_id src src_bunit src_category src_priority src_user tag url user user_bunit user_category user_priority vendor_product"),
    ("Malware", "Malware_Operations", ["malware", "operations"], "dest dest_bunit dest_category dest_nt_domain dest_priority dest_requires_av product_version signature_version tag vendor_product"),
    ("Network_Resolution", "DNS", ["network", "resolution", "dns"], "additional_answer_count answer answer_count authority_answer_count dest dest_bunit dest_category dest_port dest_priority duration message_type name query query_count query_type record_type reply_code reply_code_id response_time src src_bunit src_category src_port src_priority tag transaction_id transport ttl vendor_product"),
    ("Network_Sessions", "All_Sessions", ["network", "session"], "action dest_bunit dest_category dest_dns dest_ip dest_mac dest_nt_host dest_priority duration lease_duration lease_scope response_time signature signature_id src_bunit src_category src_dns src_ip src_mac src_nt_host src_priority tag user vendor_product"),
    ("Network_Sessions", "DHCP", ["network", "session", "dhcp"], ""),
    ("Network_Sessions", "VPN", ["network", "session", "vpn"], ""),
    ("Network_Traffic", "All_Traffic", ["network", "communicate"], "action app bytes bytes_in bytes_out channel dest dest_bunit dest_category dest_interface dest_ip dest_mac dest_port dest_priority dest_translated_ip dest_translated_port dest_zone direction duration dvc dvc_bunit dvc_category dvc_ip dvc_mac dvc_priority dvc_zone flow_id icmp_code icmp_type packets packets_in packets_out process_id protocol protocol_version response_time rule session_id src src_bunit src_category src_interface src_ip src_mac src_port src_priority src_translated_ip src_translated_port src_zone ssid tag tcp_flag transport tos ttl user vendor_account vendor_product vlan wifi"),
    ("Performance", "All_Performance", ["performance"], "dest dest_bunit dest_category dest_priority dest_should_timesync dest_should_update hypervisor_id resource_type tag"),
    ("Updates", "Updates", ["update", "status"], "dest dest_bunit dest_category dest_priority dest_should_update dvc file_hash file_name severity severity_id signature signature_id status tag vendor_product"),
    ("Vulnerabilities", "Vulnerabilities", ["report", "vulnerability"], "bugtraq category cert cve cvss dest dest_bunit dest_category dest_priority dvc dvc_bunit dvc_category dvc_priority msft mskb severity severity_id signature signature_id tag url user user_bunit user_category user_priority vendor_product xref"),
    ("Web", "Web", ["web"], "action app bytes bytes_in bytes_out cached category cookie dest dest_bunit dest_category dest_port dest_priority duration error_code http_content_type http_method http_referrer http_referrer_domain http_user_agent http_user_agent_length operation response_time site src src_bunit src_category src_priority status storage_name tag uri_path uri_query url url_domain url_length user user_bunit user_category user_priority vendor_product"),
    ("Web", "Proxy", ["web", "proxy"], ""),
    ("Interprocess_Messaging", "All_Interprocess_Messaging", ["messaging"], ""),
    ("Ticket_Management", "All_Ticket_Management", ["ticketing"], ""),
    ("Databases", "All_Databases", ["database"], ""),
    ("Event_Signatures", "Signatures", ["track_event_signatures"], "dest signature signature_id vendor_product"),
]
# Champs communs à la plupart des data models CIM, ajoutés à chaque dataset de secours.
CIM_COMMON = "dest dvc src user vendor_product tag"

# Contrainte « tag=xxx » dans la recherche de base d'un dataset CIM (fichiers JSON des data models).
TAG_RE = re.compile(r"\btag\s*=\s*\"?([\w:\-]+)\"?", re.I)


def load_cim_from_apps(app_paths):
    """Lit les data models CIM (data/models/*.json) d'une app Splunk_SA_CIM si présente.
    Retour : liste (model, dataset, tags requis (cumulés avec les parents), set(champs))."""
    out = []
    for p in app_paths:
        d = os.path.join(p, "default", "data", "models")
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if not f.endswith(".json"):
                continue
            try:
                with open(os.path.join(d, f), "rb") as fh:
                    js = json.loads(fh.read().decode("utf-8", "replace"))
            except Exception:
                continue
            model = js.get("modelName") or f[:-5]  # nom du data model
            objs = dict((o.get("objectName"), o) for o in js.get("objects", []))  # datasets par nom

            def chain(o):
                """Dataset et ses parents successifs (les tags et champs s'héritent)."""
                seen = []
                while o is not None and o not in seen:
                    seen.append(o)
                    o = objs.get(o.get("parentName"))
                return seen

            for name, o in objs.items():
                tags, fields = set(), set()  # tags requis et champs, cumulés sur la chaîne d'héritage
                for c in chain(o):
                    for cons in c.get("constraints", []):
                        tags.update(TAG_RE.findall(cons.get("search", "")))
                    for fd in c.get("fields", []):
                        fn = fd.get("fieldName")
                        if fn and not fn.startswith("_"):
                            fields.add(fn)
                    for cf in c.get("calculations", []):
                        for fd in cf.get("outputFields", []):
                            fn = fd.get("fieldName")
                            if fn:
                                fields.add(fn)
                if tags:
                    out.append((model, name, sorted(tags), fields))
    return out


def cim_table(app_paths=None):
    """Référentiel CIM à utiliser : celui de Splunk_SA_CIM s'il est présent dans les apps lues,
    sinon la table intégrée. Retour : (liste (modèle, dataset, tags, champs), libellé de la source)."""
    real = load_cim_from_apps(app_paths or [])
    if real:
        return real, "Splunk_SA_CIM"
    out = []
    parents = {}  # modèle -> champs du premier dataset (parent), hérités par les datasets sans champs propres
    for model, ds, tags, fields in CIM_FALLBACK:
        fs = set(fields.split()) | set(CIM_COMMON.split())
        if not fields and model in parents:
            fs |= parents[model]
        parents.setdefault(model, fs)
        out.append((model, ds, tags, fs))
    return out, _("table CIM intégrée")  # libellé traduit à l'appel (pas à l'import)
