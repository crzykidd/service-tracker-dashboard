"""pydantic schemas for the register API wire contract.

Source of truth for what /api/v1/register accepts. From v0.6.0 onward
this is the only register surface — the legacy /api/register compat
shim has been removed.
"""

import ipaddress
import re
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_serializer,
    model_validator,
)

_REPO_DIGEST_RE = re.compile(r"^[^@\s]{1,255}@sha256:[0-9a-f]{64}$")


class NetworkMembership(BaseModel):
    """One Docker network the container is attached to.

    Name and aliases from the first notifier; since API revision 6 also the
    network driver and the container's address on it (the Ports page needs them:
    a macvlan/ipvlan container is reachable at its own LAN IP). All of the new
    fields are optional: an older notifier omits them and the item stays
    `{"name", "aliases"}`. Docker sends `""` for "no address"; that is None here.
    Aliases are captured because they reveal compose service names.
    """

    model_config = ConfigDict(extra="forbid")

    name: str
    aliases: List[str] = []
    driver: Optional[str] = None
    ip_address: Optional[str] = None
    ipv6_address: Optional[str] = None
    mac_address: Optional[str] = None

    @field_validator("driver", mode="before")
    @classmethod
    def _driver(cls, v):
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("driver must be a string")
        v = v.strip().lower()
        if len(v) > 32:
            raise ValueError("driver must be at most 32 characters")
        return v or None

    @field_validator("ip_address", "ipv6_address", mode="before")
    @classmethod
    def _address(cls, v, info):
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError(f"{info.field_name} must be a string")
        v = v.strip()
        if not v:
            return None
        klass = ipaddress.IPv4Address if info.field_name == "ip_address" else ipaddress.IPv6Address
        try:
            return str(klass(v))
        except ValueError:
            family = "IPv4" if info.field_name == "ip_address" else "IPv6"
            raise ValueError(f"{info.field_name} is not a valid {family} address") from None

    @field_validator("mac_address", mode="before")
    @classmethod
    def _mac(cls, v):
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("mac_address must be a string")
        if not v.strip():
            return None
        from streams import normalize_mac  # lazy: streams pulls in models and the db

        mac = normalize_mac(v)
        if mac is None:
            raise ValueError("mac_address is not a valid MAC address")
        return mac

    @model_serializer(mode="wrap")
    def _drop_unset(self, handler):
        # Unreported details are absent from the stored item, not null: an older
        # notifier's networks column reads exactly as it always did.
        return {k: v for k, v in handler(self).items() if v is not None}


class PublishedPort(BaseModel):
    """One host-to-container port mapping (compose `ports:`)."""

    model_config = ConfigDict(extra="forbid")

    container_port: int
    protocol: str
    host_ip: str
    host_port: int


class ExposureObservation(BaseModel):
    """One interpreter's read of how a container is exposed.

    Produced by the notifier's YAML interpreters (v0.4.0+). Each
    interpreter that recognizes a container emits one observation
    here; the same container can be seen by multiple interpreters
    (e.g. Traefik + Dockflare on the same hostname).

    `layer` is the interpreter identifier — lowercase, underscore-
    separated by convention. STD's synthesizer maps layer to
    direction (internal/external/neither) per operator settings.
    """

    model_config = ConfigDict(extra="forbid")

    layer: str
    hostname: Optional[str] = None
    tls: Optional[bool] = None
    path_prefix: Optional[str] = None
    auth: Optional[str] = None
    details: Optional[Dict[str, Any]] = None


class ImageInfo(BaseModel):
    """What the notifier knows about the image a container was created from (API revision 5,
    notifier 0.5.0+). Observation only: STD stores it and never lets an operator edit it.

    `repo_digests` are Docker's raw `RepoDigests` (`<repo>@sha256:<64 hex>`); STD picks the
    one whose repository matches the entry's image. A malformed item is a 400. The other
    fields are display facts (the OCI image labels) and only length-limited.
    """

    model_config = ConfigDict(extra="forbid")

    id: Optional[str] = Field(default=None, max_length=100)           # local image id, sha256:<hex>
    repo_digests: Optional[List[str]] = Field(default=None, max_length=20)
    created: Optional[str] = Field(default=None, max_length=64)       # image Created, ISO 8601
    version: Optional[str] = Field(default=None, max_length=128)      # org.opencontainers.image.version
    revision: Optional[str] = Field(default=None, max_length=128)     # org.opencontainers.image.revision
    source: Optional[str] = Field(default=None, max_length=512)       # org.opencontainers.image.source

    @field_validator("repo_digests")
    @classmethod
    def _check_repo_digests(cls, value):
        for item in value or ():
            if not _REPO_DIGEST_RE.match(item):
                raise ValueError("repo_digests items must look like '<repo>@sha256:<64 hex>'")
        return value


class UrlCheckLabelSettings(BaseModel):
    """Probe settings one URL check takes from labels (API revision 10, feature `url_checks`).

    Fields as `mgmt_schemas.UrlCheckSettings` minus `enabled` (the flat toggles own that) and
    `ha_exclude`. Omitted settings keep their stored value; the ranges are the Edit page's and the
    management API's (`check_form.validate_url_check_settings`). Serialises only what was sent.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Optional[str] = None
    interval_seconds: Optional[int] = None
    timeout_seconds: Optional[int] = None
    verify_tls: Optional[bool] = None
    cert_min_days: Optional[int] = None

    @field_validator("mode", mode="before")
    @classmethod
    def _mode(cls, v):
        return v.strip().lower() if isinstance(v, str) else v

    @model_validator(mode="after")
    def _ranges(self):
        from check_form import (
            validate_url_check_settings,  # lazy: check_form pulls in models
        )

        sent = self.model_fields_set
        raw = {"mode": self.mode if "mode" in sent else None,
               "interval": self.interval_seconds if "interval_seconds" in sent else None,
               "timeout": self.timeout_seconds if "timeout_seconds" in sent else None,
               "cert_min_days": self.cert_min_days if "cert_min_days" in sent else None}
        _, errors = validate_url_check_settings(raw)
        if errors:
            names = {"interval": "interval_seconds", "timeout": "timeout_seconds"}
            first = errors[0]
            raise ValueError(f"{names.get(first['field'], first['field'])}: {first['message']}")
        return self

    @model_serializer(mode="wrap")
    def _only_sent(self, handler):
        return {k: v for k, v in handler(self).items() if k in self.model_fields_set}


class UrlChecksLabels(BaseModel):
    """`url_checks`: the internal and/or external check's label settings. A key that is absent is
    left alone; `null` hands that check's label-owned settings back to the defaults."""

    model_config = ConfigDict(extra="forbid")

    internal: Optional[UrlCheckLabelSettings] = None
    external: Optional[UrlCheckLabelSettings] = None

    @model_serializer(mode="wrap")
    def _only_sent(self, handler):
        return {k: v for k, v in handler(self).items() if k in self.model_fields_set}


def _blank_to_none(value):
    value = value.strip()
    return value or None


class RegisterPayload(BaseModel):
    """Canonical /api/v1/register request body.

    Strict: unknown keys are rejected (extra="forbid"). `host` and
    `container_name` are required; everything else is optional.
    Optional bools accept JSON true/false directly; pydantic also
    coerces the common string variants ("true"/"false") if a
    producer sends them.
    """

    model_config = ConfigDict(extra="forbid")

    # Required
    host: str
    container_name: str

    # Optional — Docker / container identity
    container_id: Optional[str] = None
    stack_name: Optional[str] = None
    docker_status: Optional[str] = None
    # Docker's HEALTHCHECK result (API revision 9). Absent/null = not reported (an older
    # notifier): the stored value is left alone. "none" = the image has no healthcheck.
    docker_health: Optional[Literal["starting", "healthy", "unhealthy", "none"]] = None
    started_at: Optional[str] = None
    timestamp: Optional[str] = None

    # Optional — URLs
    internalurl: Optional[str] = None
    externalurl: Optional[str] = None

    # Optional — health check toggles
    internal_health_check_enabled: Optional[bool] = None
    external_health_check_enabled: Optional[bool] = None

    # Optional — image metadata
    image_name: Optional[str] = None
    image_icon: Optional[str] = None

    # Optional — user-overridable fields (governed by
    # `register_field_ownership` setting at upsert time)
    group_name: Optional[str] = None
    sort_priority: Optional[int] = None

    # Optional — observed container facts (v0.6.0+). Pure observation,
    # overwritten on every register. Notifier v0.4.0+ populates these.
    networks: Optional[List[NetworkMembership]] = None
    exposed_ports: Optional[List[str]] = None
    published_ports: Optional[List[PublishedPort]] = None

    # Optional — interpreter outputs (v0.6.0 — exposure synthesis).
    # Notifier v0.4.0+ runs YAML interpreters and emits one entry per
    # interpreter that recognizes the container. None means "no
    # update — leave existing rows alone" (used by pre-v0.4.0
    # notifiers and operators who turn interpreters off). [] means
    # "this container has no interpreter matches — clear all
    # existing rows."
    exposure_observations: Optional[List[ExposureObservation]] = None

    # Optional — the image the container runs (API revision 5, notifier 0.5.0+).
    # None (absent or null) means "no update — keep the stored values"; present replaces
    # them. An older notifier never sends it, so entries stay "unknown" for digest tags.
    image_info: Optional[ImageInfo] = None

    # Optional — settings from labels (API revision 10, notifier 0.10.0+; one feature flag per key).
    # Absent = leave alone. A value writes (source `explicit_label`) unless the operator set the
    # field in the UI; an explicit null (or a blank string) returns a label-owned value to auto.
    # An invalid value is a 400 for the whole payload (the notifier validates before sending).
    description: Optional[str] = None
    friendly_name: Optional[str] = None
    image_update_policy: Optional[str] = None
    image_update_scope: Optional[str] = None
    image_tag_pattern: Optional[str] = None
    image_repo_url: Optional[str] = None
    url_checks: Optional[UrlChecksLabels] = None
    # Observation, shown on the entry; no provenance. Absent/null leaves it alone, {} clears it.
    attributes: Optional[Dict[str, Union[StrictStr, StrictInt, StrictFloat, StrictBool, None]]] = None

    @field_validator("description")
    @classmethod
    def _description(cls, v):
        from entry_rules import (
            DESCRIPTION_MAX,  # lazy: entry_rules pulls in models and the db
        )

        if v is None:
            return None
        v = _blank_to_none(v)
        if v is not None and len(v) > DESCRIPTION_MAX:
            raise ValueError(f"description is limited to {DESCRIPTION_MAX} characters")
        return v

    @field_validator("friendly_name")
    @classmethod
    def _friendly_name(cls, v):
        from entry_rules import validate_friendly_name

        value, errors = validate_friendly_name(v)
        if errors:
            raise ValueError(errors[0]["message"])
        return value

    @field_validator("image_update_policy", "image_update_scope")
    @classmethod
    def _image_update_choice(cls, v, info):
        import image_tags

        if v is None:
            return None
        v = _blank_to_none(v)
        if v is None:
            return None
        v = v.lower()
        allowed = image_tags.POLICIES if info.field_name == "image_update_policy" else image_tags.SCOPES
        if v not in allowed:
            raise ValueError("must be one of: " + ", ".join(allowed))
        return v

    @field_validator("image_tag_pattern")
    @classmethod
    def _image_tag_pattern(cls, v):
        import image_tags

        if v is None:
            return None
        v = _blank_to_none(v)
        problem = image_tags.validate_tag_pattern(v)
        if problem:
            raise ValueError(problem)
        return v

    @field_validator("image_repo_url")
    @classmethod
    def _image_repo_url(cls, v):
        from entry_rules import validate_image_repo_url

        if v is None:
            return None
        v = _blank_to_none(v)
        errors = validate_image_repo_url("image_repo_url", v)
        if errors:
            raise ValueError(errors[0]["message"])
        return v

    @field_validator("attributes")
    @classmethod
    def _attributes(cls, v):
        from streams import check_attributes

        if v is not None:
            problem = check_attributes(v)
            if problem:
                raise ValueError(problem)
        return v
