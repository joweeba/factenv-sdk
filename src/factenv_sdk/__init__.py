"""Python SDK for the factenv grading service.

    from factenv_sdk import FactEnv
    env = FactEnv("https://<host>", token="<your token>")
    ep = env.reset("vat-invoice-builder")
    result = env.grade("path/to/build", episode_id=ep.episode_id)
    print(result.reward)
"""
__version__ = "0.3.1"

from ._archive import pack_dir  # noqa: E402
from ._client import REWARD_PROFILES, FactEnv  # noqa: E402
from ._errors import (APIError, AuthenticationError, BadRequestError, FactEnvError, GradingTimeout,  # noqa: E402
                      NotFoundError, PayloadTooLargeError, PermissionDeniedError, RateLimitError, ServerError,
                      TransportError)
from ._models import Batch, Episode, Result, Task  # noqa: E402

__all__ = ["FactEnv", "pack_dir", "REWARD_PROFILES", "Task", "Episode", "Result", "Batch", "FactEnvError", "APIError",
           "TransportError", "AuthenticationError", "PermissionDeniedError", "NotFoundError", "BadRequestError",
           "PayloadTooLargeError", "RateLimitError", "ServerError", "GradingTimeout"]
