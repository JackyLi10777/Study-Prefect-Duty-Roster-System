"""Admitted synthetic composition of the existing application, not another app."""
from pathlib import Path


def run_local(contract, secret):
    from nicegui_app.services.local_synthetic_context import LocalSyntheticWorkflow, prepare_identities, authorize_role
    from nicegui_app.local_identity_provider import LocalIdentityProvider, LocalIdentityMiddleware
    from nicegui_app import runtime
    from nicegui_app.demo_contract import DemoLocalBinding
    from nicegui_app.services.demo_workspace import DemoRegistry
    if runtime._workflow is not None or runtime._guest_registry is not None:
        raise RuntimeError("Local delivery must be the only application composition owner.")
    workflow = LocalSyntheticWorkflow(contract=contract)
    registry = None
    operations = None
    try:
        identities = prepare_identities(workflow, secret=secret, directory=contract["secretDirectory"], source=contract["source"])
        # No existing guard, command owner, route or principal consumer is replaced.
        runtime._workflow = workflow
        def authorize(role, principal):
            authorize_role(workflow, identities["templates"][role], role, principal,
                runtime.require_runtime_principal_active)
        provider = LocalIdentityProvider(secret=secret, directory=contract["secretDirectory"],
            templates=identities["templates"], host="127.0.0.1:" + str(contract["port"]),
            authorize=authorize, revoke=runtime.revoke_authenticated_session)
        registry = DemoRegistry(Path(contract["demoRoot"]), binding=DemoLocalBinding(
            profile="local-delivery", host="127.0.0.1", port=contract["port"],
            application_database=Path(contract["databasePath"]), application_backups=Path(contract["backupDirectory"]),
            application_logs=Path(contract["logDirectory"]), external_delivery=False),
            owner_guard=provider.require_demo_owner)
        provider.stopped = registry.stop_owner
        from nicegui_app.main import app, run
        from nicegui_app.ui.demo_routes import install_demo_routes
        install_demo_routes(app, registry)
        # Starlette inserts the latest middleware outermost: provider establishes
        # trusted owner state before Demo's contextual HTTP boundary reads it.
        app.add_middleware(LocalIdentityMiddleware, provider=provider)
        from nicegui_app.services.local_operations import LocalOperations, LocalOperationsMiddleware
        operations = LocalOperations(contract=contract, secret=secret, workflow=workflow,
            provider=provider, registry=registry, shutdown=app.shutdown)
        # This closed host boundary validates its own exact loopback/Origin,
        # current SA and protected capability. It never accepts Cookie alone.
        app.add_middleware(LocalOperationsMiddleware, owner=operations)
        app.state.service_weave_local_delivery = {"profile": "local-delivery", "syntheticOnly": True,
            "contextId": identities["contextId"], "port": contract["port"]}
        # The owner quiesces writes before shutdown and checks process exit independently.
        run(bounded_shutdown=True)
    finally:
        try:
            if registry is not None:
                closure = registry.close()
                if closure["cleanupComplete"] is not True:
                    raise RuntimeError("Owned Demo cleanup is incomplete; retain partial evidence.")
        finally:
            try:
                workflow._dispose_database_connections()
            finally:
                if operations is not None:
                    operations.close()
