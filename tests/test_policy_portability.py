import json
from dataclasses import replace

import pytest
from roster_core.policy_portability import export_operational_policy, import_operational_policy, MAX_BYTES
from roster_policy.configurable import default_weekly_policy, SupervisorRotation, ConfigurationError


def owned():
    policy=default_weekly_policy()
    supervisor=replace(policy.businesses[0],assist_owners=tuple((day,1,f'local-{day}') for day in range(4)))
    return replace(policy,businesses=(supervisor,*policy.businesses[1:]),
                   supervisor_rotation=SupervisorRotation(('friday-local',),'substitute-local'))


def test_import_and_adoption_show_removed_settings_and_resolved_defaults(monkeypatch):
    from nicegui_app.ui import i18n
    from nicegui_app.ui.policy_settings import post_setting_changes

    monkeypatch.setattr(i18n, 'preference_get', lambda key, default: 'en')
    base = default_weekly_policy()
    posts = list(base.businesses)
    posts[1] = replace(posts[1], display_name_zh='導修室', workload_weight=2)
    posts[2] = replace(posts[2], display_name_zh='功課輔導室', workload_weight=3)
    current = replace(base, businesses=tuple(posts))
    posts[1] = base.businesses[1]
    proposed = import_operational_policy(export_operational_policy(
        replace(base, businesses=tuple(posts))), current)
    ((post, changes),) = post_setting_changes(current, proposed)
    assert 'Study Room' in post
    fields = {field: (old, new) for field, old, new in changes}
    assert fields['Chinese name'] == ('導修室', 'Use post name')
    assert float(fields['Duty workload points'][0]) == 2
    assert fields['Duty workload points'][1] == 'Default duty points'
    assert len(fields) == 2
    ((_, reverse),) = post_setting_changes(proposed, current)
    assert {key: (new, old) for key, old, new in reverse} == fields
    ordered = replace(base, display_order=tuple(post.business for post in base.display_businesses))
    assert not list(post_setting_changes(base, ordered))


def test_portable_fields_round_trip_without_exporting_people_and_preserve_target_bindings():
    source=owned()
    source=replace(source,businesses=(source.businesses[0],replace(source.businesses[1],room='509',display_name='Study Support'),*source.businesses[2:]))
    document=export_operational_policy(source)
    assert 'local-' not in document and 'friday-local' not in document and 'substitute-local' not in document
    target=owned()
    imported=import_operational_policy(document,target)
    assert imported.businesses[1].room=='509' and imported.businesses[1].display_name=='Study Support'
    assert imported.supervisor_rotation==target.supervisor_rotation
    assert imported.businesses[0].assist_owners==target.businesses[0].assist_owners
    assert import_operational_policy(export_operational_policy(imported),target)==imported


@pytest.mark.parametrize('mutate',[
    lambda doc: doc.update(version=2),
    lambda doc: doc.update(credentials='not allowed'),
    lambda doc: doc['policy']['businesses'][0].update(assist_owners=[[0,1,'foreign-person']]),
    lambda doc: doc['policy']['businesses'][1].update(business='unknown'),
    lambda doc: doc['policy']['businesses'][1].update(capacity=-1),
    lambda doc: doc['policy']['businesses'].append(doc['policy']['businesses'][0]),
])
def test_unsupported_or_private_configuration_is_rejected(mutate):
    policy=default_weekly_policy();doc=json.loads(export_operational_policy(policy));mutate(doc)
    with pytest.raises(ConfigurationError):import_operational_policy(json.dumps(doc),policy)


def test_duplicate_keys_size_and_conflicting_target_rotation_are_rejected():
    policy=default_weekly_policy();document=export_operational_policy(policy)
    with pytest.raises(ConfigurationError):import_operational_policy(document.replace('"version": 1','"version": 1, "version": 1'),policy)
    with pytest.raises(ConfigurationError):import_operational_policy(' '* (MAX_BYTES+1),policy)
    changed=replace(policy,businesses=(replace(policy.businesses[0],capacity=2),*policy.businesses[1:]))
    with pytest.raises(ConfigurationError):import_operational_policy(export_operational_policy(changed),owned())


def test_cp_profile_round_trip_and_cross_rule_rejection():
    from roster_policy.configurable import default_cp_policy, DutyTimes, TimeWindow
    from roster_core.policy_portability import decode_operational_policy
    base = default_cp_policy(f1_room='401', f2_room='402', f3_room='403')
    source = replace(base, businesses=(replace(base.businesses[0], capacity=3, display_name='Revision',
        times=DutyTimes(TimeWindow('09:00','11:00'),TimeWindow('08:45','11:15'),False)),*base.businesses[1:]))
    document = export_operational_policy(source)
    assert decode_operational_policy(document, profile='cp') == source
    assert import_operational_policy(document, base) == source
    with pytest.raises(ConfigurationError):import_operational_policy(document, default_weekly_policy())
    with pytest.raises(ConfigurationError):import_operational_policy(export_operational_policy(owned()), base)
