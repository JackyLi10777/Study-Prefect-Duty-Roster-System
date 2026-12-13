"""One ordinary post-weight owner; weights are not minutes or attendance."""
from types import MappingProxyType
from roster_policy.configurable import BusinessId, CustomBusinessId, WeeklyPolicy

ORDINARY_WEIGHT_RULE = "ordinary-post-weights-v1"
ORDINARY_WEIGHTS = MappingProxyType({
    BusinessId.ASSIST_IN_CHARGE: 1.0, BusinessId.STUDY_ROOM: 1.0,
    BusinessId.HOMEWORK_COMPLETION: 1.5, BusinessId.FORM_1_STUDY_GROUP: 1.5,
})


def ordinary_duty_weight(business: BusinessId | CustomBusinessId, policy: WeeklyPolicy | None = None) -> float:
    # Additional ordinary services use one duty point. This is a defined rule,
    # not an unknown-business fallback; CP and unvalidated strings still fail.
    if not isinstance(business, (BusinessId, CustomBusinessId)):
        raise ValueError("An ordinary business identifier is required.")
    default = 1.0 if isinstance(business, CustomBusinessId) else ORDINARY_WEIGHTS[business]
    if policy is None:
        return default
    if not isinstance(policy, WeeklyPolicy):
        raise ValueError("Ordinary workload requires a weekly policy.")
    post = next(post for post in policy.businesses if post.business == business)
    return default if post.workload_weight is None else post.workload_weight
