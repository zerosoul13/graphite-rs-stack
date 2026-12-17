"""Error types used by the conformance runner."""


class GoldenError(Exception):
    """A usage, configuration, fixture, or setup error (exit code 2)."""


class FixtureError(GoldenError):
    """A signal fixture or expected file is invalid."""


class TargetConfigError(GoldenError):
    """A target configuration is invalid or incomplete."""


class LifecycleError(GoldenError):
    """A managed target stack could not be started or stopped."""


class ObservationError(Exception):
    """One observation could not be executed against a target (exit code 1)."""
