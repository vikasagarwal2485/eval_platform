"""The built-in drivers: `single_shot`, `pipeline` and `router`. Each is `async run(ctx) -> str`."""

from app.harness.drivers import pipeline, router, single_shot

DRIVERS = {"single_shot": single_shot.run, "pipeline": pipeline.run, "router": router.run}

__all__ = ["DRIVERS"]
