"""Possible moves and renames, phase c1 (PRD 26.5, design 2): detection only, read-only surfaces."""

import logging
import sqlite3
import time
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event

import duplicates
from api_version import FEATURES
from duplicates import Facts, evaluate_pair, find_pairs
from extensions import db
from models import EntryMatch, ServiceEntry, ServiceExposure, hard_delete_entry
from tests.test_mgmt_api_keys import _bearer, _key
from tests.test_notifications import _alembic

NOW = datetime(2026, 12, 19, 12, 0, 0)
VIEWS = ("/", "/tiled_dash", "/compact_dash")


@pytest.fixture(autouse=True)
def _fresh_throttle():
    duplicates.reset_throttle()
    yield
    duplicates.reset_throttle()


@pytest.fixture
def writer(app):
    return _bearer(_key(app, "w-c1", "write")[1])


@pytest.fixture
def reader(app):
    return _bearer(_key(app, "r-c1", "read")[1])


def _mk(host, name, *, status="running", ago=0, image="ghcr.io/acme/app:1", hostnames=(), **kw):
    """A Docker entry last heard from `ago` minutes ago."""
    e = ServiceEntry(host=host, container_name=name, source="notifier", docker_status=status,
                     last_updated=datetime.now(), last_api_update=datetime.now() - timedelta(minutes=ago),
                     image_ref=image, **kw)
    db.session.add(e)
    db.session.flush()
    for h in hostnames:
        db.session.add(ServiceExposure(service_entry_id=e.id, layer="traefik", hostname=h))
    db.session.commit()
    return e.id


def _matches():
    return EntryMatch.query.order_by(EntryMatch.id).all()


def _scan():
    return duplicates.scan_locked()


def _matches_ids(app):
    with app.app_context():
        return [m.id for m in _matches()]


# --- pure rules -------------------------------------------------------------------------------


def _f(id_, host="a", name="app", **kw):
    base = dict(id=id_, host=host, name=name, display_name=name, status="running",
                last_seen=NOW, norm_name=duplicates._norm_name(name))
    base.update(kw)
    return Facts(**base)


REPO = ("ghcr.io", "acme/app")


def _rules(n, o):
    result = evaluate_pair(n, o)
    return None if result is None else {r["rule"] for r in result[1]}


def test_same_name_and_image_is_strong():
    assert _rules(_f(1, "h2", repo=REPO), _f(2, "h1", repo=REPO)) == {"same_name_image"}


def test_same_name_without_the_same_image_is_nothing():
    assert _rules(_f(1, "h2", repo=REPO), _f(2, "h1", repo=("docker.io", "library/postgres"))) is None
    assert _rules(_f(1, "h2", repo=None), _f(2, "h1", repo=None)) is None


def test_shared_hostname_is_strong_and_covers_a_rename():
    n = _f(1, "h1", "new-name", hostnames=frozenset({"app.example.com"}))
    o = _f(2, "h1", "old-name", hostnames=frozenset({"app.example.com", "other.example.com"}))
    assert _rules(n, o) == {"shared_hostname"}
    assert evaluate_pair(n, o)[0] == "rename"          # same host, different name


def test_shared_url_counts_only_when_an_operator_or_label_set_it():
    n = _f(1, "h2", "x", urls=frozenset({"http://app.lan"}))
    o = _f(2, "h1", "y", urls=frozenset({"http://app.lan"}))
    assert _rules(n, o) == {"shared_url"}
    assert evaluate_pair(n, o)[0] == "move"


def test_synthesized_urls_are_not_evidence(app):
    with app.app_context():
        a = _mk("h1", "one", ago=60, status="exited", image="a/one:1", internalurl="http://s.lan",
                internalurl_source="synthesized")
        b = _mk("h2", "two", image="a/two:1", internalurl="http://s.lan", internalurl_source="synthesized")
        c = _mk("h3", "three", ago=60, status="exited", image="a/three:1", internalurl="http://l.lan",
                internalurl_source="ui_edit")
        d = _mk("h4", "four", image="a/four:1", internalurl="http://l.lan", internalurl_source="explicit_label")
        _scan()
        assert {(m.new_entry_id, m.old_entry_id) for m in _matches()} == {(d, c)}
        assert a != b


def test_one_medium_is_not_enough_two_are():
    stack = dict(repo=REPO, stack="media")
    assert _rules(_f(1, "h2", "renamed", **stack), _f(2, "h1", "app", **stack)) is None      # stack + image only
    n = _f(1, "h1", "home-assistant", **stack)
    o = _f(2, "h1", "homeassistant", **stack)
    assert _rules(n, o) == {"same_stack_image", "same_normalized_name"}


def test_normalized_name_alone_is_one_medium():
    assert _rules(_f(1, "h2", "home-assistant", repo=REPO), _f(2, "h1", "Home_Assistant", repo=REPO)) is None


def test_friendly_name_is_medium_and_only_with_a_label_on_both_rows(app):
    stack = dict(repo=REPO, stack="s")
    n = _f(1, "h2", "alpha", friendly="database", **stack)
    o = _f(2, "h1", "beta", friendly="database", **stack)
    assert _rules(n, o) == {"same_stack_image", "same_friendly_name"}
    # alone it is one medium
    assert _rules(_f(1, "h2", "alpha", friendly="database"), _f(2, "h1", "beta", friendly="database")) is None
    with app.app_context():
        o_id = _mk("h1", "beta", ago=60, status="exited", stack_name="s", friendly_name="Database",
                   friendly_name_source="explicit_label")
        n_id = _mk("h2", "alpha", stack_name="s", friendly_name="database", friendly_name_source="ui_edit")
        _scan()
        assert _matches() == []                             # a ui_edit friendly name on N is not evidence
        db.session.get(ServiceEntry, n_id).friendly_name_source = "explicit_label"
        db.session.commit()
        _scan()
        assert len(_matches()) == 1 and _matches()[0].old_entry_id == o_id


def test_weak_evidence_never_triggers_but_is_listed():
    ports = frozenset({(8080, "tcp")})
    assert _rules(_f(1, "h2", "x", ports=ports), _f(2, "h1", "y", ports=ports)) is None
    assert _rules(_f(1, "h2", "x", aliases=frozenset({"db"})), _f(2, "h1", "y", aliases=frozenset({"db"}))) is None
    n = _f(1, "h2", repo=REPO, ports=ports, aliases=frozenset({"web"}))
    o = _f(2, "h1", repo=REPO, ports=ports, aliases=frozenset({"web"}))
    kind, reasons = evaluate_pair(n, o)
    assert {r["rule"] for r in reasons} == {"same_name_image", "shared_port", "shared_alias"}
    assert {r["strength"] for r in reasons if r["rule"].startswith("shared_p")} == {"weak"}


def test_facts_from_rows_read_ports_aliases_and_repo(app):
    with app.app_context():
        eid = _mk("h1", "web", image="ghcr.io/acme/app:2", container_id="abcdef123456789",
                  published_ports=[{"container_port": 80, "protocol": "TCP", "host_ip": "0.0.0.0", "host_port": 8080}],
                  networks=[{"name": "n", "aliases": ["abcdef123456", "web-alias"]}], stack_name="Media")
        facts = {f.id: f for f in duplicates.load_facts()}[eid]
        assert facts.repo == ("ghcr.io", "acme/app") and facts.stack == "media"
        assert facts.ports == frozenset({(8080, "tcp")})
        assert facts.aliases == frozenset({"web-alias"})         # the container's own short id is dropped


# --- eligibility -------------------------------------------------------------------------------


def _pair(app, **old_kw):
    """N (fresh, running, docker02) and O (docker01) with the same name and image."""
    with app.app_context():
        o = _mk("docker01", "web", **old_kw)
        n = _mk("docker02", "web")
        return n, o


def test_a_reported_stop_counts_at_once_even_when_fresh(app):
    with app.app_context():
        n, o = _pair(app, status="exited", ago=1)
        _scan()
        (m,) = _matches()
        assert (m.new_entry_id, m.old_entry_id, m.kind, m.status) == (n, o, "move", "open")
        assert m.reasons[0]["rule"] == "same_name_image"


def test_a_silent_old_entry_waits_for_the_threshold(app):
    with app.app_context():
        _pair(app, status="running", ago=29)
        _scan()
        assert _matches() == []
        ServiceEntry.query.filter_by(host="docker01").one().last_api_update = datetime.now() - timedelta(minutes=31)
        db.session.commit()
        _scan()
        assert len(_matches()) == 1


def test_active_active_is_never_a_candidate(app):
    with app.app_context():
        _pair(app, status="running", ago=1)
        _scan()
        assert _matches() == []


def test_the_new_side_must_be_fresh_and_not_stopped(app):
    with app.app_context():
        _mk("docker01", "web", status="exited", ago=60)
        stale_new = _mk("docker02", "web", ago=60)                 # nobody is reporting
        _scan()
        assert _matches() == []
        e = db.session.get(ServiceEntry, stale_new)
        e.last_api_update = datetime.now()
        e.docker_status = "exited"                                 # both stopped: nothing alive to have moved to
        db.session.commit()
        _scan()
        assert _matches() == []


@pytest.mark.parametrize("what", ["locked", "manual", "stream", "deleted"])
def test_ineligible_old_rows(app, what):
    with app.app_context():
        o = _mk("docker01", "web", status="exited", ago=90)
        _mk("docker02", "web")
        e = db.session.get(ServiceEntry, o)
        if what == "locked":
            e.is_static = True
        elif what == "manual":
            e.source = "manual"
        elif what == "stream":
            e.source = "stream"
        else:
            e.deleted_at = datetime.now()
        db.session.commit()
        _scan()
        assert _matches() == []


def test_a_rename_on_the_same_host(app):
    with app.app_context():
        _mk("docker01", "old-name", status="exited", ago=5, hostnames=("svc.example.com",))
        _mk("docker01", "new-name", hostnames=("svc.example.com",))
        _scan()
        (m,) = _matches()
        assert m.kind == "rename"


def test_open_match_is_dropped_when_the_old_side_comes_back(app):
    with app.app_context():
        _n, o = _pair(app, status="exited", ago=5)
        _scan()
        assert len(_matches()) == 1
        e = db.session.get(ServiceEntry, o)
        e.docker_status, e.last_api_update = "running", datetime.now()
        db.session.commit()
        result = _scan()
        assert _matches() == [] and result["dropped"] == 1


def test_open_match_is_dropped_when_an_entry_is_deleted_and_listing_hides_it(app):
    with app.app_context():
        n, o = _pair(app, status="exited", ago=5)
        _scan()
        assert duplicates.open_count() == 1
        db.session.get(ServiceEntry, o).deleted_at = datetime.now()
        db.session.commit()
        assert duplicates.open_count() == 0 and duplicates.open_matches() == []   # hidden before any rescan
        _scan()
        assert _matches() == []


def test_hard_delete_removes_the_match_rows(app):
    with app.app_context():
        _n, o = _pair(app, status="exited", ago=5)
        _scan()
        hard_delete_entry(db.session.get(ServiceEntry, o))
        db.session.commit()
        assert _matches() == []


def test_a_dismissed_pair_is_never_offered_again_either_way_round(app):
    with app.app_context():
        n, o = _pair(app, status="exited", ago=5)
        db.session.add(EntryMatch(new_entry_id=o, old_entry_id=n, kind="move", reasons=[], status="dismissed"))
        db.session.commit()
        result = _scan()
        assert result["added"] == 0
        assert [m.status for m in _matches()] == ["dismissed"]


def test_a_third_host_is_a_new_pair(app):
    with app.app_context():
        n, o = _pair(app, status="exited", ago=5)
        db.session.add(EntryMatch(new_entry_id=n, old_entry_id=o, kind="move", reasons=[], status="dismissed"))
        third = _mk("docker03", "web")
        db.session.commit()
        _scan()
        assert {(m.new_entry_id, m.old_entry_id) for m in _matches() if m.status == "open"} == {(third, o)}


def test_several_old_entries_are_ranked_by_evidence(app):
    with app.app_context():
        weak = _mk("docker01", "web-old", status="exited", ago=5, image="ghcr.io/acme/app:1", stack_name="s",
                   hostnames=("one.example.com",))
        strong = _mk("docker03", "web", status="exited", ago=5, hostnames=("web.example.com",))
        _mk("docker02", "web", hostnames=("web.example.com", "one.example.com"), stack_name="s")
        _scan()
        assert len(_matches()) == 2
        ranked = [m.old_entry_id for m in duplicates.open_matches()]
        assert ranked[0] == strong and weak in ranked          # name+image+hostname (2 strong) beats 1 strong


# --- the scan is O(n) ------------------------------------------------------------------------------


def test_scan_only_compares_entries_that_share_evidence(monkeypatch):
    facts = []
    for i in range(300):
        facts.append(_f(i + 1, f"h{i}", f"svc{i}", repo=("ghcr.io", f"acme/app{i}"),
                        status="exited" if i % 2 else "running",
                        last_seen=NOW - timedelta(minutes=(120 if i % 2 else 0))))
    calls = []
    real = duplicates.evaluate_pair
    monkeypatch.setattr(duplicates, "evaluate_pair", lambda n, o: calls.append((n.id, o.id)) or real(n, o))
    assert find_pairs(facts, NOW, 5, 30) == []
    assert calls == []                                         # nothing shared, so no pair was even looked at
    facts.append(_f(1000, "h9", "svc1", repo=("ghcr.io", "acme/app1")))      # shares name + image with entry 2
    pairs = find_pairs(facts, NOW, 5, 30)
    assert calls == [(1000, 2)] and [(p.new_id, p.old_id) for p in pairs] == [(1000, 2)]


# --- the threshold --------------------------------------------------------------------------------


def test_threshold_defaults_and_precedence(app, monkeypatch):
    with app.app_context():
        monkeypatch.setitem(app.config, "CONFIG_FROM_ENV", {})
        monkeypatch.setitem(app.config, "CONFIG_FROM_FILE", {})
        monkeypatch.setitem(app.config, "duplicate_stale_minutes", 30)
        eff = duplicates.effective_threshold(app)
        assert (eff["value"], eff["origin"], eff["env_name"]) == (30, "default", None)

        monkeypatch.setitem(app.config, "CONFIG_FROM_FILE", {"duplicate_stale_minutes": 45})
        monkeypatch.setitem(app.config, "duplicate_stale_minutes", 45)
        eff = duplicates.effective_threshold(app)
        assert (eff["value"], eff["origin"], eff["fallback"]) == (45, "file", 45)

        duplicates.save_threshold(60)
        db.session.commit()
        eff = duplicates.effective_threshold(app)
        assert (eff["value"], eff["origin"], eff["fallback"], eff["fallback_origin"]) == (60, "ui", 45, "file")

        monkeypatch.setitem(app.config, "CONFIG_FROM_ENV", {"duplicate_stale_minutes": 90})
        monkeypatch.setitem(app.config, "duplicate_stale_minutes", 90)
        eff = duplicates.effective_threshold(app)
        assert (eff["value"], eff["origin"], eff["env_name"]) == (90, "env", "DUPLICATE_STALE_MINUTES")

        monkeypatch.setitem(app.config, "CONFIG_FROM_ENV", {})
        duplicates.save_threshold(None)
        db.session.commit()
        monkeypatch.setitem(app.config, "duplicate_stale_minutes", 45)
        assert duplicates.effective_threshold(app)["origin"] == "file"


@pytest.mark.parametrize("raw,ok", [(5, True), (1440, True), ("30", True), (" 45 ", True), (4, False),
                                    (1441, False), ("abc", False), ("", False), ("1.5", False), (True, False),
                                    (30.5, False)])
def test_threshold_range(raw, ok):
    value, errors = duplicates.validate_minutes(raw)
    assert (not errors) == ok and (value is not None) == ok


def test_out_of_range_startup_value_falls_back_with_a_warning(app, monkeypatch, caplog):
    with app.app_context():
        monkeypatch.setitem(app.config, "CONFIG_FROM_ENV", {})
        monkeypatch.setitem(app.config, "CONFIG_FROM_FILE", {"duplicate_stale_minutes": 2})
        monkeypatch.setitem(app.config, "duplicate_stale_minutes", 2)
        duplicates._WARNED.clear()
        with caplog.at_level(logging.WARNING):
            eff = duplicates.effective_threshold(app)
        assert (eff["value"], eff["origin"]) == (30, "default")
        assert "duplicate_stale_minutes" in caplog.text


def test_settings_loader_accepts_the_key(monkeypatch):
    import settings_loader
    assert settings_loader.VALID_KEYS["duplicate_stale_minutes"] is int
    assert settings_loader.DEFAULT_VALUES["duplicate_stale_minutes"] == 30
    monkeypatch.setenv("DUPLICATE_STALE_MINUTES", "77")
    final, from_env, _file = settings_loader.load_settings()
    assert final["duplicate_stale_minutes"] == 77 and "duplicate_stale_minutes" in from_env


def test_the_saved_threshold_changes_what_is_offered(app):
    with app.app_context():
        _n, o = _pair(app, status="running", ago=20)
        _scan()
        assert _matches() == []
        duplicates.save_threshold(10)
        db.session.commit()
        _scan()
        assert len(_matches()) == 1 and _matches()[0].old_entry_id == o


# --- register-time hook ----------------------------------------------------------------------------


def _register_with_hostname(register, host, name, hostname):
    return register(host=host, container_name=name, docker_status="running",
                    exposure_observations=[{"layer": "traefik", "hostname": hostname}])


def test_register_of_a_new_row_finds_a_stopped_twin(app, register):
    with app.app_context():
        old = _mk("docker01", "web", status="exited", ago=2, hostnames=("web.example.com",))
    assert _register_with_hostname(register, "docker02", "web2", "web.example.com").status_code == 200
    with app.app_context():
        (m,) = _matches()
        assert m.old_entry_id == old and m.new_entry.container_name == "web2" and m.kind == "move"
        assert any(r["rule"] == "shared_hostname" for r in m.reasons)


def test_register_with_no_twin_adds_no_match(app, register):
    with app.app_context():
        _mk("docker01", "other", status="exited", ago=2, hostnames=("other.example.com",))
    assert register(host="docker02", container_name="web", docker_status="running").status_code == 200
    assert _register_with_hostname(register, "docker02", "web", "web.example.com").status_code == 200
    with app.app_context():
        assert _matches() == []


def test_an_older_notifier_payload_behaves_as_before(app, register):
    r = register(host="docker02", container_name="web")        # no status, no exposures, nothing new
    assert r.status_code == 200
    with app.app_context():
        assert _matches() == [] and ServiceEntry.query.count() == 1


def test_a_silent_twin_is_found_by_the_throttled_recheck(app, register):
    with app.app_context():
        _mk("docker01", "web", status="running", ago=10, hostnames=("web.example.com",))
    assert _register_with_hostname(register, "docker02", "web2", "web.example.com").status_code == 200
    with app.app_context():
        assert _matches() == []                                # silent for 10 minutes: not yet
        new_id = ServiceEntry.query.filter_by(host="docker02").one().id
        ServiceEntry.query.filter_by(host="docker01").one().last_api_update = datetime.now() - timedelta(minutes=40)
        db.session.commit()
    assert _register_with_hostname(register, "docker02", "web2", "web.example.com").status_code == 200
    with app.app_context():
        assert _matches() == []                                # throttled: checked a moment ago
        duplicates._LAST_CHECK[new_id] = time.monotonic() - 31 * 60
    assert _register_with_hostname(register, "docker02", "web2", "web.example.com").status_code == 200
    with app.app_context():
        assert len(_matches()) == 1


def test_register_revalidates_an_open_match(app, register):
    with app.app_context():
        old = _mk("docker01", "web", status="exited", ago=2, hostnames=("web.example.com",))
    _register_with_hostname(register, "docker02", "web2", "web.example.com")
    with app.app_context():
        assert len(_matches()) == 1
    register(host="docker01", container_name="web", docker_status="running")        # the old one came back
    with app.app_context():
        assert _matches() == [] and db.session.get(ServiceEntry, old).docker_status == "running"


def test_detection_never_changes_either_entry(app, register):
    with app.app_context():
        old = _mk("docker01", "web", status="exited", ago=2, hostnames=("web.example.com",))
        before = db.session.get(ServiceEntry, old).docker_status
    _register_with_hostname(register, "docker02", "web2", "web.example.com")
    with app.app_context():
        e = db.session.get(ServiceEntry, old)
        assert e.docker_status == before == "exited" and e.deleted_at is None and not e.is_static


def test_a_detection_error_never_fails_the_register(app, register, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bug")
    monkeypatch.setattr(duplicates, "refresh", boom)
    assert register(host="docker02", container_name="web").status_code == 200


# --- Settings -> Duplicates --------------------------------------------------------------------------


def _moved(app):
    with app.app_context():
        n, o = _pair(app, status="exited", ago=12)
        _scan()
        return n, o


def test_settings_lists_the_match_and_shows_the_badge(app, admin_client):
    n, o = _moved(app)
    html = admin_client.get("/settings?section=duplicates").get_data(as_text=True)
    assert 'id="section-duplicates"' in html
    sec = html[html.index('id="section-duplicates"'):html.index('id="section-notifications"')]
    assert 'data-match-id="' in sec and "docker01" in sec and "docker02" in sec
    assert "same container name and image repository" in sec
    assert "data-match-compare" in sec and "docker01" in sec                  # host differs
    assert "1 possible move" in html                                           # nav badge title
    assert f"/settings/duplicates/{_matches_ids(app)[0]}/merge" in sec and "/dismiss" in sec     # c2: answerable


def test_settings_page_rescans_and_empty_state(app, admin_client):
    html = admin_client.get("/settings?section=duplicates").get_data(as_text=True)
    assert 'id="duplicates-empty"' in html and "possible move" not in html.split('id="section-about"')[0]
    with app.app_context():
        _pair(app, status="exited", ago=5)                    # created without a scan
    html = admin_client.get("/settings?section=duplicates").get_data(as_text=True)
    assert 'id="duplicates-list"' in html


def test_the_badge_is_one_query(app):
    _moved(app)
    statements = []

    def hook(conn, cursor, statement, params, context, many):
        statements.append(statement)

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", hook)
        try:
            assert duplicates.open_count() == 1
        finally:
            event.remove(db.engine, "before_cursor_execute", hook)
    assert len(statements) == 1


def test_save_threshold_from_the_page(app, admin_client):
    r = admin_client.post("/settings/duplicates", data={"duplicate_stale_minutes": "45"})
    assert r.status_code == 302
    with app.app_context():
        eff = duplicates.effective_threshold(app)
        assert (eff["value"], eff["origin"]) == (45, "ui")
    html = admin_client.get("/settings?section=duplicates").get_data(as_text=True)
    assert 'value="45"' in html and "set in the UI" in html
    r = admin_client.post("/settings/duplicates/reset")
    assert r.status_code == 302
    with app.app_context():
        assert duplicates.effective_threshold(app)["origin"] == "default"


@pytest.mark.parametrize("bad", ["4", "1441", "abc", ""])
def test_invalid_threshold_is_refused(app, admin_client, bad):
    r = admin_client.post("/settings/duplicates", data={"duplicate_stale_minutes": bad})
    assert r.status_code == 400
    with app.app_context():
        assert duplicates.effective_threshold(app)["origin"] == "default"


def test_env_pinned_threshold_is_read_only(app, admin_client, monkeypatch):
    monkeypatch.setitem(app.config, "CONFIG_FROM_ENV", {"duplicate_stale_minutes": 50})
    monkeypatch.setitem(app.config, "duplicate_stale_minutes", 50)
    html = admin_client.get("/settings?section=duplicates").get_data(as_text=True)
    assert "DUPLICATE_STALE_MINUTES" in html and "readonly" in html
    admin_client.post("/settings/duplicates", data={"duplicate_stale_minutes": "99"})
    with app.app_context():
        assert duplicates.effective_threshold(app)["value"] == 50
        assert duplicates.effective_threshold(app)["origin"] == "env"


def test_scan_now_button(app, admin_client):
    with app.app_context():
        _pair(app, status="exited", ago=5)
    assert admin_client.post("/settings/duplicates/scan").status_code == 302
    with app.app_context():
        assert len(_matches()) == 1


def test_non_admin_cannot_change_the_threshold(app, client):
    assert client.post("/settings/duplicates", data={"duplicate_stale_minutes": "45"}).status_code in (302, 401, 403)
    with app.app_context():
        assert duplicates.effective_threshold(app)["origin"] == "default"


# --- Edit page notices ------------------------------------------------------------------------------


def test_notices_on_both_edit_pages(app, admin_client):
    n, o = _moved(app)
    page_n = admin_client.get(f"/edit/{n}").get_data(as_text=True)
    assert "data-duplicate-notice" in page_n and "Looks like" in page_n and "docker01" in page_n
    assert "same container name and image repository" in page_n and "Nothing has been changed" in page_n
    page_o = admin_client.get(f"/edit/{o}").get_data(as_text=True)
    assert "data-duplicate-notice" in page_o and "may have" in page_o and "moved to" in page_o and "docker02" in page_o
    assert "data-duplicate-dismiss" in page_n and "Review and merge" in page_n


def test_no_notice_without_a_match(app, admin_client):
    with app.app_context():
        eid = _mk("docker01", "alone")
    assert "data-duplicate-notice" not in admin_client.get(f"/edit/{eid}").get_data(as_text=True)


def test_notice_query_is_one_statement(app):
    n, _o = _moved(app)
    statements = []

    def hook(conn, cursor, statement, params, context, many):
        statements.append(statement)

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", hook)
        try:
            (item,) = duplicates.notices_for(n)
            assert item["role"] == "new" and item["other"].host == "docker01"
        finally:
            event.remove(db.engine, "before_cursor_execute", hook)
    assert len(statements) == 1


# --- no dashboard marker, constant queries --------------------------------------------------------------


def _count(app, admin_client, view):
    statements = []

    def hook(conn, cursor, statement, params, context, many):
        statements.append(statement)

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", hook)
        try:
            assert admin_client.get(view).status_code == 200
        finally:
            event.remove(db.engine, "before_cursor_execute", hook)
    return len(statements)


@pytest.mark.parametrize("view", VIEWS)
def test_views_issue_a_constant_number_of_queries_with_open_matches(app, admin_client, view):
    def add(n, start):
        with app.app_context():
            for i in range(start, start + n):
                _mk(f"old{i}", f"svc{i}", status="exited", ago=5, image=f"ghcr.io/acme/svc{i}:1")
                _mk(f"new{i}", f"svc{i}", image=f"ghcr.io/acme/svc{i}:1")
            _scan()
            assert EntryMatch.query.count() == start + n

    add(10, 0)
    admin_client.get(view)
    few = _count(app, admin_client, view)
    add(40, 10)
    assert _count(app, admin_client, view) == few
    html = admin_client.get(view).get_data(as_text=True)
    assert "data-duplicate" not in html and "possible move" not in html          # Q9: no marker


# --- management API --------------------------------------------------------------------------------------


def test_meta_advertises_the_feature(client):
    assert "duplicates" in FEATURES
    assert "duplicates" in client.get("/api/v1/meta").get_json()["features"]


def test_api_threshold_get_put(app, client, writer, reader):
    r = client.get("/api/v1/settings/duplicates", headers=reader)
    assert r.status_code == 200 and r.get_json() == {"stale_minutes": 30, "origin": "default"}
    assert client.put("/api/v1/settings/duplicates", json={"stale_minutes": 60}, headers=reader).status_code == 403
    r = client.put("/api/v1/settings/duplicates", json={"stale_minutes": 60}, headers=writer)
    assert r.status_code == 200 and r.get_json() == {"stale_minutes": 60, "origin": "ui"}
    assert client.get("/api/v1/settings/duplicates", headers=reader).get_json()["stale_minutes"] == 60


@pytest.mark.parametrize("body", [{}, {"stale_minutes": 4}, {"stale_minutes": 1441}, {"stale_minutes": "30"},
                                  {"stale_minutes": True}, {"minutes": 30}])
def test_api_threshold_validation(client, writer, body):
    r = client.put("/api/v1/settings/duplicates", json=body, headers=writer)
    assert r.status_code == 400
    assert client.get("/api/v1/settings/duplicates", headers=writer).get_json()["origin"] == "default"


def test_api_threshold_env_pinned_is_409(app, client, writer, monkeypatch):
    monkeypatch.setitem(app.config, "CONFIG_FROM_ENV", {"duplicate_stale_minutes": 50})
    monkeypatch.setitem(app.config, "duplicate_stale_minutes", 50)
    r = client.put("/api/v1/settings/duplicates", json={"stale_minutes": 60}, headers=writer)
    assert r.status_code == 409 and "DUPLICATE_STALE_MINUTES" in r.get_json()["error"]
    assert client.put("/api/v1/settings/duplicates", json={"stale_minutes": 50}, headers=writer).status_code == 200


def test_api_list_and_scan(app, client, writer, reader):
    with app.app_context():
        n, o = _pair(app, status="exited", ago=5)
    assert client.get("/api/v1/duplicates", headers=reader).get_json()["total"] == 0
    assert client.post("/api/v1/duplicates/scan", headers=reader).status_code == 403
    r = client.post("/api/v1/duplicates/scan", headers=writer)
    assert r.status_code == 200
    assert r.get_json() == {"ok": True, "added": 1, "updated": 0, "dropped": 0, "open": 1}
    body = client.get("/api/v1/duplicates", headers=reader).get_json()
    assert body["total"] == 1 and body["limit"] > 0
    (item,) = body["items"]
    assert item["kind"] == "move" and item["status"] == "open" and item["strength"] == "strong"
    assert item["new"]["id"] == n and item["old"]["id"] == o and item["old"]["docker_status"] == "exited"
    assert item["new"]["host"] == "docker02" and item["reasons"][0]["rule"] == "same_name_image"
    assert client.get("/api/v1/duplicates?status=nope", headers=reader).status_code == 400
    assert client.get("/api/v1/duplicates?status=dismissed", headers=reader).get_json()["total"] == 0


def test_api_scan_is_audited(app, client, writer):
    with app.app_context():
        _pair(app, status="exited", ago=5)
    client.post("/api/v1/duplicates/scan", headers=writer)
    from models import ApiAudit
    with app.app_context():
        rows = ApiAudit.query.filter_by(object_type="duplicates_scan").all()
        assert len(rows) == 1 and rows[0].changes["added"] == [0, 1]


def test_api_routes_are_in_the_openapi_registry(client):
    paths = client.get("/api/v1/openapi.json").get_json()["paths"]
    assert "get" in paths["/duplicates"] and "post" in paths["/duplicates/scan"]
    assert {"get", "put"} <= set(paths["/settings/duplicates"])


# --- migration ----------------------------------------------------------------------------------------------


PREVIOUS_HEAD = "a9c3e5b7d142"


def test_migration_on_a_fresh_db_and_over_existing_rows(tmp_path):
    db_path = str(tmp_path / "m.db")
    _alembic(tmp_path, db_path, "upgrade", PREVIOUS_HEAD)
    con = sqlite3.connect(db_path)
    con.execute("INSERT INTO service_entry (container_name, last_updated, source, is_static) "
                "VALUES ('keep', '2026-01-01 00:00:00', 'notifier', 0)")
    con.commit()
    con.close()
    _alembic(tmp_path, db_path, "upgrade", "head")
    con = sqlite3.connect(db_path)
    try:
        cols = {r[1]: r for r in con.execute("PRAGMA table_info(entry_match)")}
        assert set(cols) == {"id", "new_entry_id", "old_entry_id", "kind", "reasons", "status", "created_at",
                             "resolved_at", "resolved_by", "snapshot"}
        indexes = {r[1]: r[2] for r in con.execute("PRAGMA index_list(entry_match)")}
        assert {"ix_entry_match_new_entry_id", "ix_entry_match_old_entry_id", "ux_entry_match_pair"} <= set(indexes)
        assert indexes["ux_entry_match_pair"] == 1                                    # unique
        fks = {r[3] for r in con.execute("PRAGMA foreign_key_list(entry_match)")}
        assert fks == {"new_entry_id", "old_entry_id"}
        assert con.execute("SELECT container_name FROM service_entry").fetchall() == [("keep",)]
    finally:
        con.close()
    _alembic(tmp_path, db_path, "downgrade", PREVIOUS_HEAD)
    con = sqlite3.connect(db_path)
    try:
        assert not list(con.execute("SELECT name FROM sqlite_master WHERE name='entry_match'"))
        assert con.execute("SELECT container_name FROM service_entry").fetchall() == [("keep",)]
    finally:
        con.close()
    fresh = str(tmp_path / "fresh.db")
    _alembic(tmp_path, fresh, "upgrade", "head")
    con = sqlite3.connect(fresh)
    try:
        assert list(con.execute("SELECT name FROM sqlite_master WHERE name='entry_match'"))
    finally:
        con.close()


def test_models_and_migration_agree_on_the_indexes(app):
    with app.app_context():
        names = {i["name"] for i in db.inspect(db.engine).get_indexes("entry_match")}
        assert {"ix_entry_match_new_entry_id", "ix_entry_match_old_entry_id", "ux_entry_match_pair"} <= names
