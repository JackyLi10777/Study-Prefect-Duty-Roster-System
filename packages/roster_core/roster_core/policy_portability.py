"""Portable operational fields; target-year people and authority stay local."""
from dataclasses import replace
import json

from roster_policy.configurable import ConfigurationError, WeeklyPolicy, CpPolicy, OrdinaryEligibility, allocation_people
from roster_policy.policy_codec import (
    _unique_object, _reject_nonfinite, decode_weekly_policy, encode_weekly_policy,
    decode_cp_policy, encode_cp_policy,
)

FORMAT = 'service-weave-weekly-operations'
CP_FORMAT = 'service-weave-cp-operations'
MAX_BYTES = 100_000


def export_operational_policy(policy: WeeklyPolicy | CpPolicy) -> str:
    weekly = isinstance(policy, WeeklyPolicy)
    if weekly:
        policy = replace(policy, supervisor_rotation=None, businesses=tuple(replace(post, training_records=(), allocation_orders=tuple(
            (scope, order) for scope, order in post.allocation_orders if not allocation_people(order)))
            for post in policy.businesses))
    document = json.loads((encode_weekly_policy if weekly else encode_cp_policy)(policy))
    # Legacy operational files keep their original schema. Dynamic services
    # require their explicit policy schema even without local person bindings.
    if document['schemaVersion'] not in (3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13):
        document['schemaVersion'] = 1
    for post in document['businesses']:
        post.pop('assist_owners', None)
        if 'eligibility' in post:
            post['eligibility']['included_ids'] = []
            post['eligibility']['excluded_ids'] = []
    return json.dumps({'format': FORMAT if weekly else CP_FORMAT, 'version': 1, 'policy': document},
                      ensure_ascii=False, indent=2, allow_nan=False) + '\n'


def decode_operational_policy(document: str, *, profile: str) -> WeeklyPolicy | CpPolicy:
    if profile not in {'weekly', 'cp'}:
        raise ConfigurationError('Choose the weekly or CP rules before importing.')
    if type(document) is not str or len(document.encode('utf8')) > MAX_BYTES:
        raise ConfigurationError('Choose a UTF-8 settings file of at most 100 KB.')
    try:
        envelope = json.loads(document, object_pairs_hook=_unique_object, parse_constant=_reject_nonfinite)
    except (ValueError, RecursionError) as error:
        raise ConfigurationError('The settings file is not valid unambiguous JSON.') from error
    if (type(envelope) is not dict or set(envelope) != {'format', 'version', 'policy'}
            or envelope['format'] != (FORMAT if profile == 'weekly' else CP_FORMAT)
            or type(envelope['version']) is not int or envelope['version'] != 1):
        raise ConfigurationError('Choose a supported Service Weave operational settings profile.')
    decoder = decode_weekly_policy if profile == 'weekly' else decode_cp_policy
    imported = decoder(json.dumps(envelope['policy'], ensure_ascii=False, allow_nan=False))
    if (isinstance(imported, WeeklyPolicy) and imported.supervisor_rotation is not None
            or any(post.assist_owners or post.training_records
                   or any(allocation_people(order) for _, order in post.allocation_orders) or post.eligibility is not None
                   and (post.eligibility.included_ids or post.eligibility.excluded_ids) for post in imported.businesses)):
        raise ConfigurationError('Portable settings cannot include people or rotation candidates.')
    return imported


def import_operational_policy(document: str, current: WeeklyPolicy | CpPolicy) -> WeeklyPolicy | CpPolicy:
    imported = decode_operational_policy(document, profile='weekly' if isinstance(current, WeeklyPolicy) else 'cp')
    # Retain local person bindings. Existing policy validation rejects conflicts,
    # such as reducing capacity below a fixed owner's assigned position.
    existing = {post.business: post for post in current.businesses}
    # Profiles predating Chinese labels did not make a choice about that field.
    # Keep local labels when importing such a profile; a bilingual profile carries
    # its explicit labels (and blank labels for its other services).
    bilingual = any(post.display_name_zh for post in imported.businesses)
    # Earlier schemas did not express a workload choice. A weighted profile
    # carries its explicit weights and the default choice for its other posts.
    weighted = any(post.workload_weight is not None for post in imported.businesses)
    # Profiles predating archival carry no choice about locally archived duties.
    archival = any(post.archived for post in imported.businesses)
    scoped_orders = any(post.allocation_orders for post in imported.businesses)
    def local_orders(post):
        if post.business not in existing:
            return post.allocation_orders
        previous = existing[post.business].allocation_orders
        if not scoped_orders:
            return previous
        return tuple({**dict(post.allocation_orders), **{
            scope: order for scope, order in previous if allocation_people(order)
        }}.items())

    def local_eligibility(post):
        previous = existing[post.business].eligibility if post.business in existing else None
        if post.eligibility is None:
            # Omission does not remove a locally reviewed qualification choice.
            return previous
        return OrdinaryEligibility(post.eligibility.roles,
            previous.included_ids if previous is not None else (),
            previous.excluded_ids if previous is not None else ())
    businesses = tuple(replace(post, assist_owners=existing[post.business].assist_owners
        if post.business in existing else (),
        display_name_zh=post.display_name_zh if bilingual or post.business not in existing
        else existing[post.business].display_name_zh,
        workload_weight=post.workload_weight if weighted or post.business not in existing
        else existing[post.business].workload_weight,
        allocation_orders=local_orders(post),
        eligibility=local_eligibility(post),
        training_required=post.training_required or (post.business in existing and existing[post.business].training_required),
        training_records=existing[post.business].training_records if post.business in existing else (),
        location_id=(existing[post.business].location_id
                     if post.location_id is None and post.business in existing and post.room == existing[post.business].room
                     else post.location_id),
        public_visible=post.public_visible and (post.business not in existing or existing[post.business].public_visible),
        archived=post.archived if archival or post.business not in existing else existing[post.business].archived,
        enabled=False if not archival and post.business in existing and existing[post.business].archived
        else post.enabled) for post in imported.businesses)
    imported_ids = {post.business for post in imported.businesses}
    # An older/smaller profile cannot silently remove locally defined services.
    businesses += tuple(post for post in current.businesses if post.business not in imported_ids)
    if isinstance(current, WeeklyPolicy):
        if imported.display_order:
            order = imported.display_order + tuple(post.business for post in current.display_businesses
                if post.business not in imported_ids)
        elif current.display_order:
            # Legacy profiles did not express a display-order choice. Preserve
            # the local order and append newly introduced service identities.
            order = current.display_order + tuple(post.business for post in imported.businesses
                if post.business not in existing)
        else:
            order = ()
        locations = {location.id: location for location in current.locations}
        locations.update({location.id: location for location in imported.locations})
        return WeeklyPolicy(businesses, current.supervisor_rotation, order,
                            imported.allocation if imported.allocation is not None else current.allocation,
                            tuple(locations.values()))
    return CpPolicy(businesses)
