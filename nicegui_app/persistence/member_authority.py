"""Historical Head action classification, not a replacement for live authorization.

Command handlers must first verify the current Head through MemberPortal.
Evidence readers use the same classification without requiring a historical
actor to retain today's grant. Counterpart consent is always checked separately.
"""


def head_basis(actor_id, parties, operation="review"):
    return ("head_direct" if actor_id in parties else "head") + "_" + operation
