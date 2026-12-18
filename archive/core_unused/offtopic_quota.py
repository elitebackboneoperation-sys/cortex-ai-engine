from core.oyyo_quota import *  # noqa: F401,F403
import core.oyyo_quota as _m
globals().update({k: getattr(_m, k) for k in dir(_m) if not k.startswith("__")})