"""The API's routes, one module per port group of ``docs/port/routes.md`` (H10-4).

Each module has ``register(api: NinjaAPI, ctx: ApiContext) -> None`` and is listed in
:data:`literate_server.api.ROUTE_MODULES`. A handler calls the same ``literate.core`` functions as
the FastAPI route it ported (through the shared ``ctx``), never a copy of their rules.
"""
