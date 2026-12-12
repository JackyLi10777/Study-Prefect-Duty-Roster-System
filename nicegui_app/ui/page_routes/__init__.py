"""Register every official NiceGUI route exactly once."""

from . import access, home, members, member_setup, member_availability, member_exchanges, member_notifications, member_reciprocal, member_returns, member_waiver, member_reversal, member_policy_migration, people, showcase, stewardship, support, weekly
from . import member_security, identity_correction, login_transfer, team_memberships, system_obligations, system_occupancy, phase_b
from . import member_departures, notification_delivery, system_deadlines
from . import member_help
from . import member_availability_collection
from . import teacher_rosters
from . import attendance_exceptions
from . import data_lifecycle

__all__ = ["access", "home", "members", "member_setup", "member_availability", "member_exchanges", "member_notifications", "member_reciprocal", "member_returns", "member_waiver", "member_reversal", "member_policy_migration", "people", "showcase", "stewardship", "support", "weekly"]

from . import member_one_way_cover
from . import member_resources
