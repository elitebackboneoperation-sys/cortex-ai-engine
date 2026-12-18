from core.oyyo_bridge import *  # noqa: F401,F403
import core.oyyo_bridge as _m
globals().update({k: getattr(_m, k) for k in dir(_m) if not k.startswith("__")})