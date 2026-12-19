"""The `/api/v1` contract revision (PRD 18.1).

The revision is separate from the STD app version. An additive change to any
`/api/v1` contract (register, management, ingest) bumps `API_REVISION` by one in
the release that ships it, plus one row in `API_REVISION_HISTORY` and in the PRD
18.1 table. Breaking changes need `/api/v2`.
"""

API_REVISION = 10

# (revision, STD release, what it adds): the PRD 18.1 table as data.
API_REVISION_HISTORY = (
    (1, "<= 0.9.0",
     "/api/v1/register (v0.5.0+, canonical since v0.6.0); management API (v0.8.0, v0.9.0 additions)"),
    (2, "0.10.0",
     "meta, revision headers; update-check settings; notification channels, purge, cleanup, orphan scan; "
     "ha_publish; inventory streams and the ingest key scope"),
    (3, "0.10.1",
     "stream observability: optional snapshot_interval_seconds on the snapshot PUT; stream staleness, "
     "rejections, expected interval and missing expiry; health summary streams; inventory.missing_since"),
    (4, "0.11.0", "backup settings, backup list and run, export, import plan and apply"),
    (5, "0.12.0",
     "entries: optional image_repo_url (override for the image repository link) on create and "
     "patch; image_repo_url and image_repo_link in the entry responses; notifier.image_ref (the "
     "canonical image reference, read-only) in the entry detail; image update check: optional "
     "image_info on register (the notifier's running-image facts, absent keeps the stored values), "
     "image_update in the entry responses and image_update_policy / image_update_scope / "
     "image_tag_pattern on PATCH /entries/{id}, GET /image-updates, GET and PUT "
     "/settings/image-updates, POST /image-updates/run, features image_updates and image_info"),
    (6, "0.13.0",
     "GET /ports (container ports in use across all hosts, with conflicts; kinds published, exposed, "
     "host_network and direct), feature ports; register: optional driver, ip_address, ipv6_address and "
     "mac_address on each networks item, feature network_details"),
    (7, "0.13.1",
     "ports rows: ports_unknown and port_source; container_port / host_port / protocol may be null "
     "when ports_unknown"),
    (8, "0.13.4",
     "GET and PUT /settings/image-updates: read-only dockerhub {configured, username, source} "
     "(the optional Docker Hub login for the image check; the token is never returned)"),
    (9, "0.14.0",
     "register: optional docker_health (starting, healthy, unhealthy, none) on the payload, feature "
     "docker_health; docker_health (read-only) in the entry responses; use_docker_health on container "
     "checks (PATCH /checks/{id}, check responses, export checks)"),
    (10, "0.15.0",
     "register: settings from labels, all optional, each behind its own feature flag: description, "
     "friendly_name, image_update_policy, image_update_scope, image_tag_pattern, image_repo_url, "
     "url_checks (internal / external probe settings) and attributes; an explicit null clears a "
     "value a label set (and, with feature label_clear, on the existing label keys internalurl, "
     "externalurl, image_icon, group_name, sort_priority and the two health toggles); entries: "
     "friendly_name (create, patch, responses, ?q=) and display_name, sources (read-only) and "
     "reset on PATCH /entries/{id}, sources on checks and reset on PATCH /checks/{id}, "
     "display_name on the health summary and image-updates rows; possible moves and renames: GET "
     "/duplicates (with the differing settings and a merge snapshot), POST /duplicates/scan, POST "
     "/duplicates/{id}/merge, POST /duplicates/{id}/dismiss, GET and PUT /settings/duplicates (the "
     "threshold), feature duplicates"),
)

# `streams` is advertised from 0.10.0 even though the endpoints land in a later
# prompt (inv-04) of the same release.
FEATURES = ("register", "management", "notifications", "streams", "backup", "import",
            "image_updates", "image_info", "ports", "network_details", "docker_health",
            # One flag per register field a label can set (API revision 10), named after the payload
            # key, plus `label_clear` for null-clearing the older label keys.
            "description", "friendly_name", "image_update_policy", "image_update_scope",
            "image_tag_pattern", "image_repo_url", "url_checks", "attributes", "label_clear",
            # Possible moves and renames (management API only).
            "duplicates")
