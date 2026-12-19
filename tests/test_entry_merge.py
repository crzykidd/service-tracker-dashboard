"""Merge and dismiss for possible moves, phase c2 (PRD 26.5, design 2.6, 2.7 and 5).

The survivor is the OLD entry (Q1); every operator setting is resolved by provenance with a per-field
flip (Q2); the losing values are stored as `snapshot` (Q11)."""

import json
from datetime import datetime, timedelta

import pytest

import duplicates
import entry_merge
import jobs
import notify
import settings_store
from extensions import db
from models import (
    EntryMatch,
    Group,
    HealthCheck,
    HealthResult,
    ServiceEntry,
    ServiceExposure,
    Widget,
    ensure_container_check,
    ensure_url_checks,
)
from tests.test_duplicates import _matches, _mk, _scan
from tests.test_mgmt_api_keys import _bearer, _key
from tests.test_notifications import Factory, _add
from tests.test_state_publishing import _sync


@pytest.fixture(autouse=True)
def _fresh_throttle():
    duplicates.reset_throttle()
    yield
    duplicates.reset_throttle()


@pytest.fixture
def writer(app):
    return _bearer(_key(app, "w-c2", "write")[1])


@pytest.fixture
def reader(app):
    return _bearer(_key(app, "r-c2", "read")[1])


def _checks(*ids):
    for entry_id in ids:
        entry = db.session.get(ServiceEntry, entry_id)
        ensure_url_checks(entry)
        ensure_container_check(entry)
    db.session.commit()


def _setup(app, old=None, new=None, **kw):
    """O (docker01, stopped 5 minutes ago) and N (docker02, running), same name and image, with checks,
    scanned into one open match. Returns (n_id, o_id, match_id)."""
    with app.app_context():
        o = _mk("docker01", "web", status="exited", ago=5, **{**kw, **(old or {})})
        n = _mk("docker02", "web", **{**kw, **(new or {})})
        _checks(o, n)
        _scan()
        (m,) = _matches()
        return n, o, m.id


def _merge(app, match_id, choices=None, actor="tester"):
    with app.app_context():
        return entry_merge.merge(match_id, choices, actor=actor)


def _e(entry_id):
    return db.session.get(ServiceEntry, entry_id)


# --- the survivor keeps its identity ---------------------------------------------------------------


def test_survivor_keeps_id_checks_history_and_widget_and_takes_the_new_key(app):
    n, o, mid = _setup(app, new={"container_id": "abc123", "stack_name": "media", "image_tag": "2",
                                 "started_at": "2026-12-19T10:00:00"})
    with app.app_context():
        old = _e(o)
        widget = Widget(widget_name="w", widget_url="http://w", widget_fields=["a"])
        db.session.add(widget)
        db.session.flush()
        old.widget_id = widget.id
        old.internalurl, old.internalurl_source = "http://mine.lan", "ui_edit"
        container_id = old.container_check.id
        url_ids = sorted(c.id for c in old.checks)
        db.session.add(HealthResult(check_id=container_id, ts=datetime.utcnow(), ok=False, message="was down"))
        db.session.commit()
        widget_id = widget.id
    result = _merge(app, mid)
    assert result["survivor_id"] == o and result["removed_id"] == n and result["status"] == "merged"
    with app.app_context():
        old, gone = _e(o), _e(n)
        assert (old.host, old.container_name) == ("docker02", "web")
        assert (old.container_id, old.stack_name, old.image_tag) == ("abc123", "media", "2")
        assert old.docker_status == "running" and old.last_api_update == gone.last_api_update
        assert old.id == o and old.widget_id == widget_id
        assert sorted(c.id for c in old.checks) == url_ids
        assert HealthResult.query.filter_by(check_id=container_id).count() == 1
        assert gone.deleted_at is not None and gone.widget_id is None
        assert old.deleted_at is None
        assert old.internalurl == "http://mine.lan"                  # a UI edit is kept


def test_n_is_soft_deleted_restore_is_refused_and_register_prefers_the_survivor(app, client, writer, register):
    n, o, mid = _setup(app)
    _merge(app, mid)
    r = client.post(f"/api/v1/entries/{n}/restore", headers=writer)
    assert r.status_code == 409
    resp = register(host="docker02", container_name="web", docker_status="running")
    assert resp.status_code == 200
    with app.app_context():
        assert _e(n).deleted_at is not None and _e(o).deleted_at is None
        assert _e(o).last_api_update > datetime.now() - timedelta(minutes=1)
        assert ServiceEntry.query.filter_by(host="docker02", container_name="web", deleted_at=None).count() == 1


def test_the_match_records_the_answer_and_the_snapshot(app):
    n, o, mid = _setup(app, old={"description": "old text", "description_source": "explicit_label"},
                       new={"description": "new text", "description_source": "explicit_label"})
    _merge(app, mid, actor="alice")
    with app.app_context():
        m = db.session.get(EntryMatch, mid)
        assert m.status == "merged" and m.resolved_by == "alice" and m.resolved_at is not None
        snap = m.snapshot
        assert snap["survivor_id"] == o and snap["removed_id"] == n
        assert snap["overwritten"]["host"] == "docker01"             # what O lost
        assert snap["overwritten"]["description"] == "old text"
        assert snap["choices"]["description"] == "new"
        json.dumps(snap)                                             # JSON-safe


def test_merge_is_one_transaction_a_failure_changes_nothing(app, monkeypatch):
    n, o, mid = _setup(app)

    def boom(entry):
        raise RuntimeError("synth failed")

    monkeypatch.setattr("synthesizer.synthesize_for_entry", boom)
    with app.app_context(), pytest.raises(RuntimeError):
        entry_merge.merge(mid, None, actor="x")
    with app.app_context():
        assert _e(o).host == "docker01" and _e(n).deleted_at is None
        assert db.session.get(EntryMatch, mid).status == "open"


# --- fields by provenance (design 2.7 rows, section 5) -----------------------------------------------


def _group(name):
    g = Group.query.filter_by(group_name=name).first() or Group(group_name=name)
    db.session.add(g)
    db.session.flush()
    return g.id


def test_ui_edit_beats_a_label_and_ties_follow_the_rules(app):
    with app.app_context():
        apps, media = _group("Apps"), _group("Media")
        db.session.commit()
    n, o, mid = _setup(
        app,
        old={"group_id": apps, "group_source": "ui_edit", "description": "mine",
             "description_source": "ui_edit", "sort_priority": 5, "sort_priority_source": "explicit_label",
             "friendly_name": "Old name", "friendly_name_source": "ui_edit"},
        new={"group_id": media, "group_source": "explicit_label", "description": "theirs",
             "description_source": "ui_edit", "sort_priority": 9, "sort_priority_source": "explicit_label",
             "friendly_name": "New name", "friendly_name_source": "explicit_label"})
    _merge(app, mid)
    with app.app_context():
        e = _e(o)
        assert e.group.group_name == "Apps" and e.group_source == "ui_edit"        # ui beats label
        assert e.description == "mine" and e.description_source == "ui_edit"       # ui tie: O
        assert e.sort_priority == 9 and e.sort_priority_source == "explicit_label"  # label tie: N
        assert e.friendly_name == "Old name" and e.friendly_name_source == "ui_edit"
        assert e.notifier_reported_group_name == _e(n).notifier_reported_group_name


def test_a_label_on_the_new_entry_fills_an_automatic_value(app):
    n, o, mid = _setup(app, old={"image_icon": "old.svg"},
                       new={"image_icon": "new.svg", "image_icon_source": "explicit_label",
                            "image_update_policy": "tags", "image_update_policy_source": "explicit_label",
                            "image_tag_pattern": "v.*", "image_tag_pattern_source": "explicit_label",
                            "image_repo_url": "https://example.com/r", "image_repo_url_source": "explicit_label"})
    _merge(app, mid)
    with app.app_context():
        e = _e(o)
        assert (e.image_icon, e.image_icon_source) == ("new.svg", "explicit_label")
        assert (e.image_update_policy, e.image_update_policy_source) == ("tags", "explicit_label")
        assert (e.image_tag_pattern, e.image_repo_url) == ("v.*", "https://example.com/r")


def test_old_auto_value_is_replaced_and_new_auto_ties_to_new(app):
    n, o, mid = _setup(app, old={"sort_priority": 3}, new={"sort_priority": 4})
    _merge(app, mid)
    with app.app_context():
        assert _e(o).sort_priority == 4 and _e(o).sort_priority_source is None


def test_flipping_a_field_takes_the_other_side_with_its_source(app):
    with app.app_context():
        apps, media = _group("Apps"), _group("Media")
        db.session.commit()
    n, o, mid = _setup(app, old={"group_id": apps, "group_source": "ui_edit"},
                       new={"group_id": media, "group_source": "explicit_label"})
    with app.app_context():
        rows = {r["key"]: r for r in entry_merge.plan(db.session.get(EntryMatch, mid))}
        assert rows["group"]["default"] == "old" and rows["group"]["differs"]
        assert "label" in rows["group"]["note"]
    _merge(app, mid, {"group": "new"})
    with app.app_context():
        e = _e(o)
        assert e.group.group_name == "Media" and e.group_source == "explicit_label"
        snap = db.session.get(EntryMatch, mid).snapshot
        assert snap["choices"]["group"] == "new" and snap["overwritten"]["group"] == "Apps"


def test_unknown_choice_field_or_side_is_refused(app):
    n, o, mid = _setup(app)
    for bad in ({"nope": "new"}, {"group": "both"}):
        with app.app_context(), pytest.raises(entry_merge.MergeError) as exc:
            entry_merge.merge(mid, bad)
        assert exc.value.status == 400
    with app.app_context():
        assert _e(o).host == "docker01"


def test_url_checks_follow_provenance_per_check(app):
    n, o, mid = _setup(app)
    with app.app_context():
        old, new = _e(o), _e(n)
        oi, ni = old.url_check("internal"), new.url_check("internal")
        oi.enabled, oi.enabled_source = True, "ui_edit"
        ni.enabled, ni.enabled_source = False, "explicit_label"
        oe, ne = old.url_check("external"), new.url_check("external")
        oe.enabled, oe.enabled_source = False, None
        ne.enabled, ne.enabled_source = True, "explicit_label"
        ne.interval_seconds, ne.settings_source = 120, "explicit_label"
        oe.interval_seconds = 30
        ids = (oi.id, oe.id)
        db.session.commit()
    _merge(app, mid)
    with app.app_context():
        old = _e(o)
        assert old.url_check("internal").enabled is True and old.url_check("internal").id == ids[0]
        assert old.url_check("internal").enabled_source == "ui_edit"
        ext = old.url_check("external")
        assert ext.id == ids[1] and ext.enabled is True and ext.enabled_source == "explicit_label"
        assert ext.interval_seconds == 120 and ext.settings_source == "explicit_label"


# --- URLs, exposures, synthesizer ------------------------------------------------------------------------


def test_exposures_move_to_the_survivor_and_urls_are_resynthesized(app):
    n, o, mid = _setup(app, old={"externalurl": "https://old.example.com", "externalurl_source": "synthesized",
                                 "internalurl": "http://pinned.lan", "internalurl_source": "ui_edit"})
    with app.app_context():
        settings_store.save_exposure_settings({"traefik": "external"}, {})
        db.session.add(ServiceExposure(service_entry_id=o, layer="traefik", hostname="old.example.com"))
        db.session.add(ServiceExposure(service_entry_id=n, layer="traefik", hostname="new.example.com", tls=True))
        db.session.commit()
        import synthesizer
        synthesizer.synthesize_for_entry(_e(n))
        db.session.commit()
    _merge(app, mid)
    with app.app_context():
        rows = ServiceExposure.query.filter_by(service_entry_id=o).all()
        assert [r.hostname for r in rows] == ["new.example.com"]
        assert ServiceExposure.query.filter_by(service_entry_id=n).count() == 0
        e = _e(o)
        assert e.internalurl == "http://pinned.lan" and e.internalurl_source == "ui_edit"
        assert e.externalurl and "new.example.com" in e.externalurl


def test_a_label_url_on_the_new_entry_replaces_a_synthesized_one(app):
    n, o, mid = _setup(app, old={"internalurl": "http://syn.lan", "internalurl_source": "synthesized"},
                       new={"internalurl": "http://label.lan", "internalurl_source": "explicit_label"})
    _merge(app, mid)
    with app.app_context():
        e = _e(o)
        assert (e.internalurl, e.internalurl_source) == ("http://label.lan", "explicit_label")


# --- operator-owned extras --------------------------------------------------------------------------------


def test_ha_publish_is_or_ed_and_widget_follows_the_survivor(app):
    n, o, mid = _setup(app)
    with app.app_context():
        widget = Widget(widget_name="nw", widget_url="http://nw", widget_fields=["a"])
        db.session.add(widget)
        db.session.flush()
        _e(n).widget_id = widget.id
        _e(n).ha_publish = True
        wid = widget.id
        db.session.commit()
    _merge(app, mid)
    with app.app_context():
        assert _e(o).ha_publish is True                  # N's opt-in carries over
        assert _e(o).widget_id == wid and _e(n).widget_id is None     # O had none: N's moves


def test_survivors_own_widget_wins_over_the_new_one(app):
    n, o, mid = _setup(app)
    with app.app_context():
        w_old = Widget(widget_name="o", widget_url="http://o", widget_fields=["a"])
        w_new = Widget(widget_name="n", widget_url="http://n", widget_fields=["a"])
        db.session.add_all([w_old, w_new])
        db.session.flush()
        _e(o).widget_id, _e(n).widget_id = w_old.id, w_new.id
        old_id, new_id = w_old.id, w_new.id
        db.session.commit()
    _merge(app, mid)
    with app.app_context():
        assert _e(o).widget_id == old_id and _e(n).widget_id == new_id     # the loser detaches at purge


def test_service_checks_are_reparented_and_the_container_check_restarts(app):
    n, o, mid = _setup(app)
    with app.app_context():
        svc = HealthCheck(service_entry_id=n, kind="service", name="db port", check_type="tcp",
                          target="db:5432", enabled=True)
        db.session.add(svc)
        old = _e(o)
        container = old.container_check
        container.last_ok, container.last_message, container.consecutive_failures = False, "exited", 4
        container.last_checked_at = datetime.utcnow()
        db.session.commit()
        svc_id, container_id = svc.id, container.id
    jobs._run_requests.clear()
    _merge(app, mid)
    with app.app_context():
        assert db.session.get(HealthCheck, svc_id).service_entry_id == o
        container = db.session.get(HealthCheck, container_id)
        assert container.service_entry_id == o
        assert (container.last_ok, container.last_checked_at, container.consecutive_failures) == (None, None, 0)
    assert container_id in jobs._pending_run_requests()
    jobs._run_requests.clear()


def test_image_state_is_recomputed_from_the_new_image(app):
    n, o, mid = _setup(app, old={"image_update_state": "update", "image_update_latest": "9",
                                 "image_info": {"version": "old"}},
                       new={"image_info": {"version": "new"}})
    with app.app_context():
        _e(n).image_ref = "ghcr.io/acme/app:2"
        db.session.commit()
    _merge(app, mid)
    with app.app_context():
        e = _e(o)
        assert e.image_ref == "ghcr.io/acme/app:2" and e.image_info == {"version": "new"}
        assert e.image_update_latest != "9"             # the old reference's verdict is gone


def test_other_matches_are_reevaluated(app):
    with app.app_context():
        o = _mk("docker01", "web", status="exited", ago=5)
        o2 = _mk("docker03", "web", status="exited", ago=5)
        n = _mk("docker02", "web")
        _checks(o, o2, n)
        _scan()
        assert len(_matches()) == 2
        mid = next(m.id for m in _matches() if m.old_entry_id == o)
    with app.app_context():
        o2 = next(m.old_entry_id for m in _matches() if m.old_entry_id != o)
    _merge(app, mid)
    with app.app_context():
        open_rows = [m for m in _matches() if m.status == "open"]
        # The pair naming N went with N; the survivor (now reporting) is a fresh candidate against the
        # other stopped entry, found by the re-evaluation.
        assert [(m.new_entry_id, m.old_entry_id) for m in open_rows] == [(o, o2)]
        assert db.session.get(EntryMatch, mid).status == "merged"


# --- refusals --------------------------------------------------------------------------------------------


def test_merge_is_refused_when_the_old_side_came_back(app):
    n, o, mid = _setup(app)
    with app.app_context():
        e = _e(o)
        e.docker_status, e.last_api_update = "running", datetime.now()
        db.session.commit()
        with pytest.raises(entry_merge.MergeError) as exc:
            entry_merge.merge(mid, None)
    assert exc.value.status == 409 and "reporting again" in exc.value.message
    with app.app_context():
        assert _e(o).host == "docker01" and db.session.get(EntryMatch, mid).status == "open"


@pytest.mark.parametrize("what", ["deleted", "locked", "new_silent"])
def test_merge_is_refused_when_eligibility_no_longer_holds(app, what):
    n, o, mid = _setup(app)
    with app.app_context():
        if what == "deleted":
            _e(n).deleted_at = datetime.now()
        elif what == "locked":
            _e(o).is_static = True
        else:
            _e(n).last_api_update = datetime.now() - timedelta(hours=3)
        db.session.commit()
        with pytest.raises(entry_merge.MergeError) as exc:
            entry_merge.merge(mid, None)
    assert exc.value.status == 409


def test_an_answered_match_cannot_be_merged_or_dismissed_again(app):
    n, o, mid = _setup(app)
    _merge(app, mid)
    with app.app_context():
        for call in (lambda: entry_merge.merge(mid, None), lambda: entry_merge.dismiss(mid)):
            with pytest.raises(entry_merge.MergeError) as exc:
                call()
            assert exc.value.status == 409
        with pytest.raises(entry_merge.MergeError) as exc:
            entry_merge.merge(99999, None)
        assert exc.value.status == 404


# --- dismiss ----------------------------------------------------------------------------------------------


def test_dismiss_changes_nothing_and_the_pair_is_not_offered_again(app):
    n, o, mid = _setup(app)
    with app.app_context():
        entry_merge.dismiss(mid, actor="bob")
        m = db.session.get(EntryMatch, mid)
        assert m.status == "dismissed" and m.resolved_by == "bob" and m.resolved_at is not None
        assert _e(o).host == "docker01" and _e(n).deleted_at is None
        _scan()
        assert [x.status for x in _matches()] == ["dismissed"]


# --- Home Assistant / MQTT (publisher stub) ----------------------------------------------------------------


def test_merge_clears_n_and_republishes_o_with_the_new_host(app):
    fake = Factory()
    notify.set_client_factory(fake)
    _add(app, config={"host": "mqtt.lan", "ha_discovery": True})
    pub = notify.get_publisher()
    pub.reload_now(app)
    client = fake.clients[0]
    n, o, mid = _setup(app)
    with app.app_context():
        _e(o).ha_publish = _e(n).ha_publish = True
        db.session.commit()
        _sync(pub, app)
        node = settings_store.get_instance_id()
    client.published.clear()
    _merge(app, mid)
    assert pub.sync_pending()                               # the commit listener asked; nothing was sent inline
    assert client.published == []
    with app.app_context():
        pub.request_sync(force=True)
        pub.run_sync_now(app)
    cleared = {t for t, payload, _q, retain in client.published if payload == "" and retain}
    assert f"std/entry/{n}/state" in cleared and any(f"entry_{n}_state" in t for t in cleared)
    sent = {t: p for t, p, _q, _r in client.published if p}
    assert json.loads(sent[f"std/entry/{o}/state"])["host"] == "docker02"
    assert any(f"entry_{o}_state" in t for t in sent) and node


# --- management API ----------------------------------------------------------------------------------------


def test_api_merge_with_choices_and_audit(app, client, writer, reader):
    with app.app_context():
        apps, media = _group("Apps"), _group("Media")
        db.session.commit()
    n, o, mid = _setup(app, old={"group_id": apps, "group_source": "ui_edit"},
                       new={"group_id": media, "group_source": "explicit_label"})
    listed = client.get("/api/v1/duplicates", headers=reader).get_json()["items"][0]
    fields = {f["key"]: f for f in listed["fields"]}
    assert fields["group"]["default"] == "old" and fields["group"]["old"] == "Apps"
    assert client.post(f"/api/v1/duplicates/{mid}/merge", headers=reader).status_code == 403
    r = client.post(f"/api/v1/duplicates/{mid}/merge", json={"choices": {"group": "new"}}, headers=writer)
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["ok"] and body["survivor_id"] == o and body["removed_id"] == n
    assert body["changes"]["host"] == ["docker01", "docker02"] and body["changes"]["group"] == ["Apps", "Media"]
    from models import ApiAudit
    with app.app_context():
        row = ApiAudit.query.filter_by(object_type="duplicate").one()
        assert row.object_id == str(mid) and row.changes["host"] == ["docker01", "docker02"]
        assert _e(o).group.group_name == "Media"
    done = client.get("/api/v1/duplicates?status=merged", headers=reader).get_json()
    assert done["total"] == 1 and done["items"][0]["snapshot"]["survivor_id"] == o
    assert done["items"][0]["fields"] == []
    assert client.post(f"/api/v1/duplicates/{mid}/merge", headers=writer).status_code == 409


def test_api_merge_validation_and_404(app, client, writer):
    n, o, mid = _setup(app)
    r = client.post(f"/api/v1/duplicates/{mid}/merge", json={"choices": {"bogus": "new"}}, headers=writer)
    assert r.status_code == 400
    assert client.post(f"/api/v1/duplicates/{mid}/merge", json={"nope": 1}, headers=writer).status_code in (400, 422)
    assert client.post("/api/v1/duplicates/9999/merge", headers=writer).status_code == 404
    assert client.post("/api/v1/duplicates/9999/dismiss", headers=writer).status_code == 404
    with app.app_context():
        assert _e(o).host == "docker01"


def test_api_dismiss_is_audited(app, client, writer, reader):
    n, o, mid = _setup(app)
    assert client.post(f"/api/v1/duplicates/{mid}/dismiss", headers=reader).status_code == 403
    r = client.post(f"/api/v1/duplicates/{mid}/dismiss", headers=writer)
    assert r.status_code == 200 and r.get_json() == {"ok": True, "id": mid, "status": "dismissed"}
    assert client.post(f"/api/v1/duplicates/{mid}/dismiss", headers=writer).status_code == 409
    from models import ApiAudit
    with app.app_context():
        row = ApiAudit.query.filter_by(object_type="duplicate").first()
        assert row.changes == {"status": ["open", "dismissed"]}


def test_api_routes_are_in_the_openapi_registry(client):
    paths = client.get("/api/v1/openapi.json").get_json()["paths"]
    assert "post" in paths["/duplicates/{id}/merge"] and "post" in paths["/duplicates/{id}/dismiss"]


# --- UI ----------------------------------------------------------------------------------------------------


def test_settings_page_offers_merge_with_a_comparison_and_dismiss(app, admin_client):
    with app.app_context():
        apps = _group("Apps")
        db.session.commit()
    n, o, mid = _setup(app, old={"group_id": apps, "group_source": "ui_edit"},
                       new={"description": "x", "description_source": "explicit_label"})
    html = admin_client.get("/settings?section=duplicates").get_data(as_text=True)
    sec = html[html.index('id="section-duplicates"'):html.index('id="section-notifications"')]
    assert f"/settings/duplicates/{mid}/merge" in sec and f"/settings/duplicates/{mid}/dismiss" in sec
    assert 'name="choice_group"' in sec and 'name="choice_description"' in sec
    assert 'value="old" checked' in sec                      # the ui_edit group is preselected for the old side


def test_ui_merge_with_a_flip_then_lands_on_the_survivor(app, admin_client):
    with app.app_context():
        apps, media = _group("Apps"), _group("Media")
        db.session.commit()
    n, o, mid = _setup(app, old={"group_id": apps, "group_source": "ui_edit"},
                       new={"group_id": media, "group_source": "explicit_label"})
    r = admin_client.post(f"/settings/duplicates/{mid}/merge", data={"choice_group": "new"})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/edit/{o}")
    with app.app_context():
        e = _e(o)
        assert e.group.group_name == "Media" and e.host == "docker02" and _e(n).deleted_at is not None
        assert db.session.get(EntryMatch, mid).resolved_by == "admin"


def test_ui_merge_of_a_stale_match_flashes_and_changes_nothing(app, admin_client):
    n, o, mid = _setup(app)
    with app.app_context():
        _e(o).docker_status, _e(o).last_api_update = "running", datetime.now()
        db.session.commit()
    r = admin_client.post(f"/settings/duplicates/{mid}/merge", data={}, follow_redirects=True)
    assert r.status_code == 200 and "reporting again" in r.get_data(as_text=True)
    with app.app_context():
        assert _e(o).host == "docker01"


def test_ui_dismiss_from_the_edit_page(app, admin_client):
    n, o, mid = _setup(app)
    page = admin_client.get(f"/edit/{n}").get_data(as_text=True)
    assert f"/settings/duplicates/{mid}/dismiss" in page
    r = admin_client.post(f"/settings/duplicates/{mid}/dismiss", data={"next": f"/edit/{n}"})
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/edit/{n}")
    with app.app_context():
        assert db.session.get(EntryMatch, mid).status == "dismissed"
    assert "data-duplicate-notice" not in admin_client.get(f"/edit/{n}").get_data(as_text=True)


def test_non_admin_cannot_merge_or_dismiss(app, client):
    n, o, mid = _setup(app)
    for action in ("merge", "dismiss"):
        r = client.post(f"/settings/duplicates/{mid}/{action}", data={})
        assert r.status_code in (302, 401, 403)
    with app.app_context():
        assert db.session.get(EntryMatch, mid).status == "open"


def test_default_side_rules():
    d = entry_merge.default_side
    assert d("ui_edit", "explicit_label") == "new" and d("explicit_label", "ui_edit") == "old"
    assert d("ui_edit", "ui_edit") == "old"                       # tie on ui_edit: the old entry
    assert d("explicit_label", "explicit_label") == "new"         # tie on a label: the new entry
    assert d(None, None) == "new" and d("synthesized", None) == "new" and d(None, "synthesized") == "old"
    assert d("explicit_label", "synthesized") == "new"


def test_resolved_list_shows_the_answer(app, admin_client):
    n, o, mid = _setup(app)
    _merge(app, mid, actor="admin")
    html = admin_client.get("/settings?section=duplicates").get_data(as_text=True)
    assert 'id="duplicates-resolved"' in html and "merged" in html
