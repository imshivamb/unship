"""The Unship recorder: request lines and call counts from a running ASGI app.

Wire it into an app::

    from unship.collect.recorder import Recording, RequestRecorder

    recording = Recording.from_env(packages=[Path(__file__).parent])
    if recording:
        app.add_middleware(RequestRecorder, recording=recording)
    # and in the lifespan: async with recording.running(app_version=VERSION): ...
"""

from unship.collect.recorder.asgi import RequestRecorder
from unship.collect.recorder.redact import REDACTED, Redactor
from unship.collect.recorder.session import Recording
from unship.collect.recorder.sink import RecordingConfig

__all__ = ["REDACTED", "Recording", "RecordingConfig", "Redactor", "RequestRecorder"]
